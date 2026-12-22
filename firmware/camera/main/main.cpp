// MassVision camera board (ESP32-S3 N16R8 + OV5640): INT8 TFLite-Micro classification ON THE CHIP.
// Wireless link to the scale board = ESP-NOW broadcast (same protocol as the proven bench link):
//   scale -> camera : HB:<n>:<ch>   HEALTH?   SNAP:<id>:<q>
//   camera -> scale : HBA:<n>   ACK:<id>   RES:<id>:<classIdx>:<conf permille>:<margin permille>
//                     FAIL:<id>:<why>   HEALTH:<temp x10>:<heapKB>:<psramKB>:<up s>:<lastId>:<lastOk>:<cpu MHz>:<ch>
// Diagnostics (so the app can explain a failed recognition and show the picture):
//   camera -> scale : DIAG:<id>:<brightness>:<contrast>:<sharpness x10>:<i1>:<c1>:<i2>:<c2>:<i3>:<c3>:<model ms>:<camera ms>:<jpeg bytes>
//                     LOG:<text>   (one-line events for the app's live log)
//   scale -> camera : IMG?:<id> (send me the last picture)  DIAG?:<id> (repeat the statistics)  K:<id&0xFF>:<seq> (chunk received)
//   camera -> scale : IMG:<id>:<len>:<w>:<h>:<chunks>:<camMs>  then chunks 0xD1,<id&0xFF>,<seq lo>,<seq hi>,<=200 bytes ; IMGDONE:<id> | NOIMG:<id>
// Which model runs here (the scale takes the names from this, so a new model needs no new scale firmware):
//   scale -> camera : INFO?      camera -> scale : MODEL:<number of names>:<firmware>:<sha256 of the model>   LBL:<i>:<name>
//   RES ends with the first four digits of that sha256, so a result is never read with the names of another model.
// Update over the air, ordered by the server and passed on by the scale. This board joins the Wi-Fi only for the download:
//   scale -> camera : UN:<wifi name>\n<password>   UF:<camera|model>:<bytes>:<sha256>   UG:<ticket>:<server>
//   camera -> scale : UPD:start   UPD:p:<percent>   UPD:ok   UPD:fail:<why>
// The camera is powered only for the shot (init -> 3 warm-up frames -> grab -> deinit), then the model runs.
// The picture is rotated 180 degrees before classification because the board is mounted upside down.
#include <algorithm>
#include <cmath>
#include <cstring>
#include <string>
#include <cstdio>
#include <cstdlib>
#include <cstdarg>
#include "nvs.h"
#include "nvs_flash.h"
#include "esp_system.h"
#include "esp_camera.h"
#include "img_converters.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "esp_rom_sys.h"
#include "esp_wifi.h"
#include "esp_now.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/temperature_sensor.h"
#include "tensorflow/lite/micro/micro_interpreter.h"
#include "tensorflow/lite/micro/micro_mutable_op_resolver.h"
#include "tensorflow/lite/schema/schema_generated.h"
#include "camera_pins.h"
#include "model_manifest.h"
#include "classes.h"
#define FW_VERSION "2.2.0"                          // set by tools/version.py
#include "secure_link.h"
#include "esp_random.h"
#include "esp_http_client.h"
#include "esp_crt_bundle.h"
#include "esp_ota_ops.h"
#include "esp_partition.h"
#include "mbedtls/sha256.h"
#include "freertos/semphr.h"
#if CAMERA_GPIO_VERIFIED != 1
#error "Verify exact OV5640 camera schematic first"
#endif
extern const unsigned char _binary_model_tflite_start[] asm("_binary_model_tflite_start");
static const char *TAG = "freshscale-camera";
static tflite::MicroInterpreter *net = nullptr;
static uint8_t *arena = nullptr;
static constexpr size_t kArenaBytes = 4 * 1024 * 1024;
static constexpr int kMostClasses = 24, kModelHeader = 1024;
static int classCount = kClassCount;                      // of the model that runs: the built-in one, or your own from the "model" partition
static char className[kMostClasses][64];
static char modelSha[65] = FRESHSCALE_MODEL_SHA256;
static volatile bool infoReq = false, updateReq = false;
static bool confirmed = false;                            // this firmware has reached the scale: keep it
static struct { char ssid[33], pass[65], kind[8], sha[65], ticket[40], server[128]; volatile int size; volatile int have; } upd;
static temperature_sensor_handle_t tsens = nullptr;

static uint8_t BCAST[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
static volatile bool pending = false, healthReq = false;
static volatile int pendId = 0;
static volatile int64_t lastHb = 0;
static volatile int hbCh = 0;
static int lastId = -1, lastIdx = -1, lastConf = 0, lastMargin = 0, curCh = 1, hopIdx = 0;
static bool lastOk = false, busy = false, linkOk = false;
static int64_t lastHop = 0;
static const uint8_t chOrder[] = {1, 6, 11, 2, 3, 4, 5, 7, 8, 9, 10, 12, 13};
// ---- diagnostics of the last shot
struct CamDiag { int id = -1; bool stats = false; int mean = 0, std = 0, sharp = 0; int idx[3] = {-1, -1, -1}; int conf[3] = {0, 0, 0}; int inferMs = 0, camMs = 0, jpgLen = 0; };
static CamDiag dg;
static struct { int init = 0, settle = 0, frames = 0, grab = 0, decode = 0, deinit = 0, prep = 0, invoke = 0, total = 0; } tm;   // stage timings (ms) of the last shot
static uint8_t *lastJpg = nullptr;
static size_t lastJpgLen = 0;
static int lastJpgId = -1, lastW = 0, lastH = 0;
static constexpr size_t kJpgCap = 54000;                  // the scale board has no PSRAM: it can hold about this much
// Which part of the 640x480 picture the model looks at (set from the app, kept in flash): centre x, centre y, side
static int roiCx = 320, roiCy = 240, roiSz = 480;
static volatile bool roiNew = false; static volatile int nRoiCx = 320, nRoiCy = 240, nRoiSz = 480;
static volatile int pendMode = 0;                        // 0 = normal, 1 = picture only (training photos), 2 = picture only for the computer's model
static volatile bool warmReq = false, coolReq = false;    // the scale asks the camera to wake up early (an item was just placed) or to sleep
static bool warmOn = false; static int64_t warmAt = 0, lastUse = 0;
static volatile bool imgReq = false, diagReq = false, ackFlag = false;
static volatile int imgReqId = 0, diagReqId = 0, ackId = -1, ackSeq = -1;

static inline int64_t ms() { return esp_timer_get_time() / 1000; }

// With a key (FS:LINK over USB) only encrypted messages are sent and accepted: see secure_link.h
static SecureLink secure;
static SemaphoreHandle_t sealLock = nullptr;
static void linkSend(const void *m, size_t n) {
  if (!secure.on()) { esp_now_send(BCAST, (const uint8_t *)m, n); return; }
  uint8_t p[SecureLink::kMaxPacket];
  xSemaphoreTake(sealLock, portMAX_DELAY); const size_t k = secure.seal(m, n, p); xSemaphoreGive(sealLock);
  if (k) esp_now_send(BCAST, p, k);
}
static void nowSend(const char *fmt, ...) {
  char m[120];
  va_list a; va_start(a, fmt); vsnprintf(m, sizeof(m), fmt, a); va_end(a);
  linkSend(m, strlen(m));
}
static void on_recv(const esp_now_recv_info_t *info, const uint8_t *data, int len) {
  if (secure.on()) {
    static uint8_t text[SecureLink::kMaxPacket]; size_t n;
    const SecureLink::Result r = secure.open(data, len, text, n);
    if (r == SecureLink::GREET) { static int64_t last = 0; if (ms() - last > 100) { last = ms(); linkSend("", 0); } }
    if (r != SecureLink::MESSAGE) return;
    data = text; len = (int)n;
  }
  static char buf[SecureLink::kMaxPacket + 1]; int n = len < (int)SecureLink::kMaxPacket ? len : (int)SecureLink::kMaxPacket; memcpy(buf, data, n); buf[n] = 0;
  if (!strncmp(buf, "HB:", 3)) {
    const char *pc = strchr(buf + 3, ':'); int hc = pc ? atoi(pc + 1) : 0;
    if (hc >= 1 && hc <= 13) hbCh = hc;
    lastHb = ms(); nowSend("HBA:%s", buf + 3);
  } else if (!strcmp(buf, "HEALTH?")) healthReq = true;
  else if (!strncmp(buf, "K:", 2)) { ackId = atoi(buf + 2); const char *pc = strchr(buf + 2, ':'); ackSeq = pc ? atoi(pc + 1) : -1; ackFlag = true; }
  else if (!strncmp(buf, "ROI:", 4)) {
    int a = 0, b = 0, c = 0;
    if (sscanf(buf + 4, "%d:%d:%d", &a, &b, &c) == 3 && c >= 64 && c <= 480 && a >= 0 && a <= 640 && b >= 0 && b <= 480) { nRoiCx = a; nRoiCy = b; nRoiSz = c; roiNew = true; }
  }
  else if (!strcmp(buf, "INFO?")) infoReq = true;
  else if (buf[0] == 'U' && buf[2] == ':' && secure.on() && !updateReq) {      // the Wi-Fi password is among these: only over the encrypted link
    char *rest = nullptr;
    if (buf[1] == 'N' && (rest = strchr(buf + 3, '\n'))) { *rest = 0; snprintf(upd.ssid, sizeof(upd.ssid), "%.32s", buf + 3); snprintf(upd.pass, sizeof(upd.pass), "%.64s", rest + 1); upd.have = upd.have | 1; }
    else if (buf[1] == 'F') { int size = 0; if (sscanf(buf + 3, "%7[a-z]:%d:%64[0-9a-f]", upd.kind, &size, upd.sha) == 3 && size > 0) { upd.size = size; upd.have = upd.have | 2; } }
    else if (buf[1] == 'G' && (rest = strchr(buf + 3, ':')) && upd.have == 3) {
      *rest = 0; snprintf(upd.ticket, sizeof(upd.ticket), "%.39s", buf + 3); snprintf(upd.server, sizeof(upd.server), "%.127s", rest + 1); updateReq = true;
    }
  }
  else if (!strncmp(buf, "WARM:", 5)) warmReq = true;
  else if (!strncmp(buf, "COOL:", 5)) coolReq = true;
  else if (!strncmp(buf, "IMG?:", 5)) { imgReqId = atoi(buf + 5); imgReq = true; }
  else if (!strncmp(buf, "DIAG?:", 6)) { diagReqId = atoi(buf + 6); diagReq = true; }
  else if (!strncmp(buf, "SNAP:", 5)) {
    int id = atoi(buf + 5);
    nowSend("ACK:%d", id);
    if (busy) return;
    if (id == lastId) {                       // scale repeated an old request: answer again from memory
      diagReqId = id; diagReq = true;
      if (lastOk) nowSend("RES:%d:%d:%d:%d:%.4s", id, lastIdx, lastConf, lastMargin, modelSha); else nowSend("FAIL:%d:earlier", id);
    } else if (!pending) { const char *pq = strchr(buf + 5, ':'); pendMode = pq ? atoi(pq + 1) : 0; pendId = id; pending = true; }
  }
}

static void hop_loop() {
  int64_t now = ms();
  int h = hbCh;                                     // the scale announces its own channel in every heartbeat: jump straight there
  if (h >= 1 && h <= 13 && h != curCh && lastHb && now - lastHb < 3000) {
    curCh = h; for (size_t i = 0; i < sizeof(chOrder); i++) if (chOrder[i] == h) hopIdx = i;
    esp_wifi_set_channel(h, WIFI_SECOND_CHAN_NONE); lastHop = now; ESP_LOGI(TAG, "following scale to ch %d", h);
  }
  bool ok = lastHb && now - lastHb < 4500;
  if (ok != linkOk) { linkOk = ok; ESP_LOGI(TAG, "link %s ch=%d", ok ? "up" : "lost, scanning", curCh); }
  if (!ok && now - lastHop > 1300) {
    lastHop = now; hopIdx = (hopIdx + 1) % sizeof(chOrder); curCh = chOrder[hopIdx];
    esp_wifi_set_channel(curCh, WIFI_SECOND_CHAN_NONE);
  }
}
static void send_health() {
  float t = 0; if (tsens) temperature_sensor_get_celsius(tsens, &t);
  nowSend("HEALTH:%d:%u:%u:%u:%d:%d:%d:%d", (int)(t * 10), (unsigned)(esp_get_free_heap_size() / 1024),
          (unsigned)(heap_caps_get_free_size(MALLOC_CAP_SPIRAM) / 1024), (unsigned)(ms() / 1000), lastId, lastOk ? 1 : 0,
          CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ, curCh);
}

// ---- set-up over USB: the Install page of the app gives this board the key of the link. It never needs Wi-Fi settings. ----
static void usb_setup_task(void *) {
  setvbuf(stdin, nullptr, _IONBF, 0); setvbuf(stdout, nullptr, _IONBF, 0);
  std::string line;
  while (true) {
    const int ch = fgetc(stdin);
    if (ch == EOF) { clearerr(stdin); vTaskDelay(pdMS_TO_TICKS(20)); continue; }
    if (ch != '\n' && ch != '\r') { if (line.size() < 1024) line.push_back((char)ch); else line.clear(); continue; }
    if (line.empty()) continue;
    const std::string command = std::move(line); line.clear();
    if (command == "FS?") { printf("FS:HELLO:camera:1\n"); fflush(stdout); }
    else if (command == "status") {
      printf("{\"ev\":\"status\",\"fw\":\"massvision-camera " FW_VERSION "\",\"ch\":%d,\"link\":%s,\"lastId\":%d,\"lastOk\":%s,\"psramKB\":%u}\n", curCh,
             linkOk ? "true" : "false", lastId, lastOk ? "true" : "false", (unsigned)(heap_caps_get_free_size(MALLOC_CAP_SPIRAM) / 1024));
      fflush(stdout);
    } else if (command.rfind("FS:LINK:", 0) == 0) {
      uint8_t key[32]; nvs_handle_t nh; bool ok = false;
      if (SecureLink::parseKey(command.c_str() + 8, key) && nvs_open("fs", NVS_READWRITE, &nh) == ESP_OK) { ok = nvs_set_blob(nh, "lk", key, 32) == ESP_OK && nvs_commit(nh) == ESP_OK; nvs_close(nh); }
      printf(ok ? "FS:LINKED\n" : "FS:ERROR:the key was not saved\n"); fflush(stdout);
      if (ok) { vTaskDelay(pdMS_TO_TICKS(300)); esp_restart(); }
    }
  }
}

static bool camera_start() {
  camera_config_t cfg{};
  cfg.pin_pwdn = CAM_PWDN; cfg.pin_reset = CAM_RESET; cfg.pin_xclk = CAM_XCLK;
  cfg.pin_sccb_sda = CAM_SDA; cfg.pin_sccb_scl = CAM_SCL;
  cfg.pin_d0 = CAM_D0; cfg.pin_d1 = CAM_D1; cfg.pin_d2 = CAM_D2; cfg.pin_d3 = CAM_D3;
  cfg.pin_d4 = CAM_D4; cfg.pin_d5 = CAM_D5; cfg.pin_d6 = CAM_D6; cfg.pin_d7 = CAM_D7;
  cfg.pin_vsync = CAM_VSYNC; cfg.pin_href = CAM_HREF; cfg.pin_pclk = CAM_PCLK;
  cfg.xclk_freq_hz = 20000000; cfg.ledc_timer = LEDC_TIMER_0; cfg.ledc_channel = LEDC_CHANNEL_0;
  cfg.pixel_format = PIXFORMAT_JPEG; cfg.frame_size = FRAMESIZE_QVGA;   // 320x240: the model sees the same answers (tested on 190 photos) and decoding is ~4x cheaper
  cfg.jpeg_quality = 14; cfg.fb_count = 1; cfg.fb_location = CAMERA_FB_IN_PSRAM;
  cfg.grab_mode = CAMERA_GRAB_WHEN_EMPTY;
  return esp_camera_init(&cfg) == ESP_OK;
}
// The sensor is powered only for the shot, so its auto-exposure starts from scratch every time: keep taking frames until
// the JPEG size stops changing (a dark, un-settled frame is tiny; once exposure has converged the size becomes steady).
// The sensor's own automatic defaults are kept on purpose: forcing AEC2 / a higher gain ceiling produced a black frame.
static void camera_tune() {
  sensor_t *sn = esp_camera_sensor_get();
  if (sn) ESP_LOGI(TAG, "sensor pid 0x%x", (unsigned)sn->id.PID);
}
static int camera_settle() {
  size_t prev = 0; int steady = 0, i = 0;
  for (; i < 32; i++) {
    camera_fb_t *w = esp_camera_fb_get();
    const size_t l = w ? w->len : 0;
    if (w) esp_camera_fb_return(w);
    if (i >= 3 && prev && l && (size_t)labs((long)l - (long)prev) * 100 / prev < 6) steady++; else steady = 0;   // exposure is steady when 2 frames in a row have the same size
    prev = l;
    if (steady >= 2) break;
    vTaskDelay(pdMS_TO_TICKS(30));
  }
  return i + 1;
}
// Your own model, if there is one: a 1024-byte header (see backend/app/updates.py) and the .tflite behind it. Read where it lies, not copied.
static const uint8_t *own_model() {
  const esp_partition_t *part = esp_partition_find_first(ESP_PARTITION_TYPE_DATA, (esp_partition_subtype_t)0x40, "model");
  static uint8_t head[kModelHeader];
  if (!part || esp_partition_read(part, 0, head, sizeof(head)) != ESP_OK || memcmp(head, "MVM1", 4)) return nullptr;
  uint32_t count, length; memcpy(&count, head + 4, 4); memcpy(&length, head + 8, 4);
  if (count < 2 || count > kMostClasses || length < 1000 || length > part->size - kModelHeader) return nullptr;
  const void *at = nullptr; esp_partition_mmap_handle_t handle;
  if (esp_partition_mmap(part, 0, kModelHeader + length, ESP_PARTITION_MMAP_DATA, &at, &handle) != ESP_OK) return nullptr;
  uint8_t sum[32]; mbedtls_sha256((const uint8_t *)at + kModelHeader, length, sum, 0);
  if (memcmp(sum, head + 16, 32)) { esp_partition_munmap(handle); ESP_LOGE(TAG, "the stored model is damaged: using the built-in one"); return nullptr; }
  head[511] = 0; int i = 0;
  for (char *save = nullptr, *name = strtok_r((char *)head + 64, ",", &save); name && i < (int)count; name = strtok_r(nullptr, ",", &save)) snprintf(className[i++], sizeof(className[0]), "%s", name);
  if (i != (int)count) { esp_partition_munmap(handle); return nullptr; }
  classCount = i; for (int k = 0; k < 32; k++) snprintf(modelSha + 2 * k, 3, "%02x", sum[k]);
  return (const uint8_t *)at + kModelHeader;
}
static bool net_open(const uint8_t *data);
static bool net_start() {
  arena = (uint8_t *)heap_caps_aligned_alloc(16, kArenaBytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!arena) { ESP_LOGE(TAG, "Insufficient PSRAM"); return false; }
  const uint8_t *own = own_model();
  if (own && net_open(own)) return true;
  if (own) ESP_LOGE(TAG, "your own model does not fit this firmware: using the built-in one");
  classCount = kClassCount; strcpy(modelSha, FRESHSCALE_MODEL_SHA256);
  for (int i = 0; i < kClassCount; i++) snprintf(className[i], sizeof(className[0]), "%s", kClasses[i]);
  return net_open(_binary_model_tflite_start);
}
static bool net_open(const uint8_t *data) {
  const tflite::Model *model = tflite::GetModel(data);
  if (model->version() != TFLITE_SCHEMA_VERSION) return false;
  static tflite::MicroMutableOpResolver<20> resolver;       // ops used by the exported classifier (+ common extras)
  static bool filled = false;
  if (!filled) { filled = true;
  resolver.AddConv2D(); resolver.AddDepthwiseConv2D(); resolver.AddFullyConnected(); resolver.AddMaxPool2D(); resolver.AddAveragePool2D();
  resolver.AddMean(); resolver.AddReshape(); resolver.AddSoftmax(); resolver.AddQuantize(); resolver.AddDequantize(); resolver.AddAdd();
  resolver.AddMul(); resolver.AddPad(); resolver.AddRelu(); resolver.AddRelu6(); resolver.AddLogistic(); resolver.AddSqueeze(); resolver.AddConcatenation();
  }
  delete net;
  net = new tflite::MicroInterpreter(model, resolver, arena, kArenaBytes);
  if (net->AllocateTensors() != kTfLiteOk) return false;
  const TfLiteTensor *in = net->input(0), *out = net->output(0);
  if (in->type != kTfLiteInt8 || out->type != kTfLiteInt8 || in->dims->size != 4 || in->dims->data[0] != 1 || in->dims->data[3] != 3 ||
      out->dims->data[out->dims->size - 1] != classCount) return false;
  ESP_LOGI(TAG, "INT8 model ready, tensor arena used %u bytes", (unsigned)net->arena_used_bytes());
  return true;
}
static void send_diag(int id) {
  if (dg.id != id || !dg.stats) return;
  nowSend("DIAG:%d:%d:%d:%d:%d:%d:%d:%d:%d:%d:%d:%d:%d", id, dg.mean, dg.std, dg.sharp, dg.idx[0], dg.conf[0], dg.idx[1], dg.conf[1],
          dg.idx[2], dg.conf[2], dg.inferMs, dg.camMs, dg.jpgLen);
}
// Send the last picture to the scale board in 200-byte chunks, each acknowledged (same proven scheme as the bench tests).
static void send_image(int id) {
  if (!lastJpg || lastJpgId != id || !lastJpgLen) { nowSend("NOIMG:%d", id); return; }
  busy = true;
  const int CH = 200; const int n = (int)((lastJpgLen + CH - 1) / CH);
  char meta[64]; snprintf(meta, sizeof(meta), "IMG:%d:%u:%d:%d:%d:%d", id, (unsigned)lastJpgLen, lastW, lastH, n, dg.camMs);
  uint8_t pkt[204]; const int64_t began = ms();
  for (int sq = 0; sq < n; sq++) {
    const int off = sq * CH; const int cl = (int)(lastJpgLen - off < (size_t)CH ? lastJpgLen - off : CH);
    pkt[0] = 0xD1; pkt[1] = id & 0xFF; pkt[2] = sq & 0xFF; pkt[3] = sq >> 8; memcpy(pkt + 4, lastJpg + off, cl);
    bool ok = false;
    for (int tries = 0; tries < 25 && !ok; tries++) {
      if (sq == 0 || tries > 2) { linkSend(meta, strlen(meta)); esp_rom_delay_us(2500); }
      ackFlag = false; linkSend(pkt, 4 + cl);
      const int64_t t0 = ms();
      while (ms() - t0 < 30) {
        if (ackFlag && ackId == (id & 0xFF) && ackSeq == sq) { ok = true; break; }
        if (ms() - t0 < 6) esp_rom_delay_us(150); else vTaskDelay(1);
      }
    }
    if (!ok) { nowSend("LOG:picture send stopped at part %d of %d", sq, n); busy = false; return; }
    if ((sq & 7) == 7) vTaskDelay(1);                      // keep the idle task fed
  }
  nowSend("IMGDONE:%d", id);
  ESP_LOGW(TAG, "picture %d sent: %u bytes in %lld ms", id, (unsigned)lastJpgLen, (long long)(ms() - began));
  busy = false;
}
// Take one picture (camera on only for this) and classify it. Returns false on any failure; why = short reason.
// Always keeps the JPEG and measures brightness / contrast / sharpness of what the model sees, so a failure can be explained.
// The sensor takes ~0.7 s to start and ~0.8 s for its exposure to settle. When the scale sees an item arrive it sends WARM so that
// all of this happens while the weight is still settling; the shot itself then only grabs a frame. It sleeps again after 12 s unused.
static bool warm_up(int64_t *tInit, int64_t *tSettle, int *frames) {
  if (warmOn && (ms() - warmAt) < 30000) { *tInit = 0; *tSettle = 0; *frames = 0; warmAt = ms(); return true; }     // already awake
  if (warmOn) { esp_camera_deinit(); warmOn = false; }
  int64_t a = ms();
  if (!camera_start()) return false;
  camera_tune(); *tInit = ms() - a;
  a = ms(); *frames = camera_settle(); *tSettle = ms() - a;
  warmOn = true; warmAt = ms();
  return true;
}
static void cool_down() { if (warmOn) { esp_camera_deinit(); warmOn = false; } }
static bool shoot_and_classify(int id, int mode, int &idx, int &confPm, int &marginPm, const char *&why) {
  dg = CamDiag(); dg.id = id;
  if (lastJpg) { free(lastJpg); lastJpg = nullptr; }
  lastJpgLen = 0; lastJpgId = -1;
  const int64_t t0 = ms(); tm = {};
  why = "init";
  int64_t tp = ms(), tInit = 0, tSettle = 0; int warm = 0;
  if (!warm_up(&tInit, &tSettle, &warm)) return false;
  tm.init = (int)tInit; tm.settle = (int)tSettle; tm.frames = warm;
  why = "grab";
  tp = ms(); camera_fb_t *frame = esp_camera_fb_get(); tm.grab = (int)(ms() - tp);
  if (!frame) { cool_down(); return false; }
  const int w = frame->width, h = frame->height;
  lastW = w; lastH = h;
  ESP_LOGI(TAG, "exposure settled after %d frames, picture %u bytes", warm, (unsigned)frame->len);
  if (frame->len <= kJpgCap) {                          // keep the picture so the app can show it if recognition fails
    lastJpg = (uint8_t *)heap_caps_malloc(frame->len, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (lastJpg) { memcpy(lastJpg, frame->buf, frame->len); lastJpgLen = frame->len; lastJpgId = id; }
  } else nowSend("LOG:picture is %uKB: too big to send, not kept", (unsigned)(frame->len / 1024));
  if (mode == 2) {                                      // the computer runs the model: nothing else to do here, no decoding needed
    esp_camera_fb_return(frame); lastUse = ms(); dg.camMs = (int)(ms() - t0); dg.jpgLen = (int)lastJpgLen; idx = 0; confPm = 0; marginPm = 0;
    if (!lastJpg) { why = "mem"; return false; }
    return true;
  }
  why = "mem";
  uint8_t *rgb = (uint8_t *)heap_caps_malloc((size_t)w * h * 3, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  tp = ms(); bool ok = rgb && fmt2rgb888(frame->buf, frame->len, frame->format, rgb); tm.decode = (int)(ms() - tp);
  esp_camera_fb_return(frame); tm.deinit = 0; lastUse = ms();     // the sensor stays awake for a few seconds (retries are instant); the main loop puts it to sleep
  dg.camMs = (int)(ms() - t0); dg.jpgLen = (int)lastJpgLen;
  if (!ok) { if (rgb) free(rgb); why = rgb ? "decode" : "mem"; return false; }
  why = "infer";
  TfLiteTensor *input = net->input(0);
  const int tw = input->dims->data[2], th = input->dims->data[1];
  const float k = w / 640.0f;                           // the area is given in 640x480 coordinates
  const int side = std::max(32, std::min((int)(roiSz * k), std::min(w, h)));
  const int ox = std::max(0, std::min((int)(roiCx * k) - side / 2, w - side)), oy = std::max(0, std::min((int)(roiCy * k) - side / 2, h - side));
  const float scale = input->params.scale;
  uint8_t *lum = (uint8_t *)heap_caps_malloc((size_t)tw * th, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (scale <= 0 || !lum) { free(rgb); if (lum) free(lum); return false; }
  tp = ms();
  for (int y = 0; y < th; y++) for (int x = 0; x < tw; x++) {
    const int py = oy + (side - 1 - y * side / th), px = ox + (side - 1 - x * side / tw);   // centre square, rotated 180 degrees
    const uint8_t *pix = &rgb[(py * w + px) * 3];
    lum[y * tw + x] = (uint8_t)((pix[0] * 77 + pix[1] * 150 + pix[2] * 29) >> 8);
    for (int ch = 0; ch < 3; ch++) {
      const int q = (int)lroundf(pix[ch] / scale) + input->params.zero_point;
      input->data.int8[(y * tw + x) * 3 + ch] = (int8_t)std::max(-128, std::min(127, q));
    }
  }
  free(rgb);
  {                                                     // picture statistics
    const long n = (long)tw * th; long long sum = 0, sum2 = 0, grad = 0;
    for (long i = 0; i < n; i++) { sum += lum[i]; sum2 += (long long)lum[i] * lum[i]; }
    for (int y = 0; y < th - 1; y++) for (int x = 0; x < tw - 1; x++) {
      const int a = lum[y * tw + x];
      grad += abs((int)lum[y * tw + x + 1] - a) + abs((int)lum[(y + 1) * tw + x] - a);
    }
    const double mean = (double)sum / n, var = (double)sum2 / n - mean * mean;
    dg.mean = (int)lround(mean); dg.std = (int)lround(sqrt(var > 0 ? var : 0));
    dg.sharp = (int)lround((double)grad * 10.0 / ((double)(tw - 1) * (th - 1)));
    dg.stats = true;
  }
  free(lum); tm.prep = (int)(ms() - tp);
  if (mode >= 1) { idx = 0; confPm = 0; marginPm = 0; return true; }       // picture only: statistics and the JPEG are enough
  const int64_t began = esp_timer_get_time();
  if (net->Invoke() != kTfLiteOk) return false;
  dg.inferMs = (int)((esp_timer_get_time() - began) / 1000); tm.invoke = dg.inferMs;
  ESP_LOGI(TAG, "inference %d ms", dg.inferMs);
  const TfLiteTensor *output = net->output(0);
  float p[kMostClasses], peak = -1.e9f, total = 0;
  for (int i = 0; i < kClassCount; i++) { p[i] = (output->data.int8[i] - output->params.zero_point) * output->params.scale; peak = std::max(peak, p[i]); }
  for (int i = 0; i < kClassCount; i++) { p[i] = expf(p[i] - peak); total += p[i]; }
  int top = -1, runner = -1, third = -1;
  for (int i = 0; i < kClassCount; i++) {
    p[i] /= total;
    if (top < 0 || p[i] > p[top]) { third = runner; runner = top; top = i; }
    else if (runner < 0 || p[i] > p[runner]) { third = runner; runner = i; }
    else if (third < 0 || p[i] > p[third]) third = i;
  }
  if (top < 0 || runner < 0) return false;
  const int order[3] = {top, runner, third};
  for (int k = 0; k < 3; k++) if (order[k] >= 0) { dg.idx[k] = order[k]; dg.conf[k] = (int)lroundf(p[order[k]] * 1000); }
  idx = top; confPm = (int)lroundf(p[top] * 1000); marginPm = (int)lroundf((p[top] - p[runner]) * 1000);
  ESP_LOGW(TAG, "-> %s %d permille (margin %d) | brightness %d contrast %d sharpness %d", className[top], confPm, marginPm, dg.mean, dg.std, dg.sharp);
  return true;
}
static void do_capture(int id) {
  busy = true; lastId = id; lastOk = false;
  int idx = 0, c = 0, m = 0; const char *why = "?";
  const int mode = pendMode; pendMode = 0;
  int64_t t0 = ms();
  nowSend("LOG:snap %d: taking %s", id, mode == 2 ? "a picture for the computer" : (mode == 1 ? "a picture only" : "picture"));
  if (shoot_and_classify(id, mode, idx, c, m, why)) {
    lastOk = true; lastIdx = idx; lastConf = c; lastMargin = m;
    send_diag(id);                                    // statistics first, then the result (the scale waits briefly for both)
    nowSend("RES:%d:%d:%d:%d:%.4s", id, idx, c, m, modelSha);
    vTaskDelay(2); send_diag(id);                     // a second copy in case the first was lost on the air
  } else {
    send_diag(id);
    nowSend("FAIL:%d:%s", id, why);
  }
  tm.total = (int)(ms() - t0);
  nowSend("TIME:%d:%d:%d:%d:%d:%d:%d:%d:%d:%d", id, tm.init, tm.settle, tm.frames, tm.grab, tm.decode, tm.deinit, tm.prep, tm.invoke, tm.total);
  nowSend("LOG:snap %d %s in %d ms (brightness %d, contrast %d, sharpness %d)", id, lastOk ? "ok" : why, (int)(ms() - t0), dg.mean, dg.std, dg.sharp);
  ESP_LOGW(TAG, "snap %d %s in %lld ms", id, lastOk ? "OK" : why, (long long)(ms() - t0));
  busy = false;
}

static void send_info() {
  nowSend("MODEL:%d:%s:%s", classCount, FW_VERSION, modelSha);
  for (int i = 0; i < classCount; i++) { vTaskDelay(pdMS_TO_TICKS(6)); nowSend("LBL:%d:%s", i, className[i]); }
}

// ---- update over the air --------------------------------------------------------------------------------------------------------------
// The file is only used when its SHA-256 is the one that came over the encrypted link. Firmware goes to the free half of the flash; a model
// goes to its own place, and its first block is written last, so a download that stops half-way leaves no valid model behind.
static volatile bool gotIp = false;
static void on_ip(void *, esp_event_base_t, int32_t, void *) { gotIp = true; }
static const char *download() {
  const bool firmware = !strcmp(upd.kind, "camera");
  const esp_partition_t *to = firmware ? esp_ota_get_next_update_partition(nullptr) : esp_partition_find_first(ESP_PARTITION_TYPE_DATA, (esp_partition_subtype_t)0x40, "model");
  if (!to || upd.size > (int)to->size || upd.size < kModelHeader) return "The camera board has no room for this file. Install its firmware once with the cable";
  static bool listening = false; if (!listening) { listening = true; esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_ip, nullptr); }
  wifi_config_t wifi{}; memcpy(wifi.sta.ssid, upd.ssid, strlen(upd.ssid)); memcpy(wifi.sta.password, upd.pass, strlen(upd.pass));
  gotIp = false; esp_wifi_set_ps(WIFI_PS_NONE); esp_wifi_set_max_tx_power(74);
  if (esp_wifi_set_config(WIFI_IF_STA, &wifi) != ESP_OK) return "The Wi-Fi settings are not valid";
  for (int tries = 0; tries < 4 && !gotIp; tries++) { esp_wifi_connect(); for (int i = 0; i < 80 && !gotIp; i++) vTaskDelay(pdMS_TO_TICKS(100)); }
  if (!gotIp) return "The camera board could not join the Wi-Fi";
  const std::string url = std::string(upd.server) + "/api/device/update/" + upd.ticket;
  esp_http_client_config_t cfg{}; cfg.url = url.c_str(); cfg.timeout_ms = 15000; cfg.crt_bundle_attach = esp_crt_bundle_attach; cfg.buffer_size = 4096;
  esp_http_client_handle_t http = esp_http_client_init(&cfg);
  if (!http) return "The server address is not valid";
  const char *why = nullptr; esp_ota_handle_t ota = 0; static uint8_t part[4096], first[4096]; mbedtls_sha256_context sum; mbedtls_sha256_init(&sum); mbedtls_sha256_starts(&sum, 0);
  int done = 0, shown = -5;
  if (esp_http_client_open(http, 0) != ESP_OK) why = "The camera board could not reach the server";
  else if (esp_http_client_fetch_headers(http) != upd.size || esp_http_client_get_status_code(http) != 200) why = "The server did not send the file";
  else if (firmware ? esp_ota_begin(to, upd.size, &ota) != ESP_OK : esp_partition_erase_range(to, 0, (upd.size + 4095) & ~4095) != ESP_OK) why = "The memory of the camera board could not be prepared";
  while (!why && done < upd.size) {
    int n = 0; const int want = std::min((int)sizeof(part), (int)upd.size - done);
    while (n < want) { const int got = esp_http_client_read(http, (char *)part + n, want - n); if (got <= 0) break; n += got; }
    if (n < want) { why = "The download stopped half-way"; break; }
    mbedtls_sha256_update(&sum, part, n);
    if (firmware) { if (esp_ota_write(ota, part, n) != ESP_OK) why = "Writing to the camera board failed"; }
    else if (done == 0) memcpy(first, part, n);
    else if (esp_partition_write(to, done, part, n) != ESP_OK) why = "Writing to the camera board failed";
    done += n;
    if (done * 100LL / upd.size >= shown + 5) { shown = (int)(done * 100LL / upd.size); nowSend("UPD:p:%d", shown); }
    vTaskDelay(1);
  }
  esp_http_client_close(http); esp_http_client_cleanup(http);
  uint8_t digest[32]; char hex[65]; mbedtls_sha256_finish(&sum, digest); mbedtls_sha256_free(&sum);
  for (int k = 0; k < 32; k++) snprintf(hex + 2 * k, 3, "%02x", digest[k]);
  if (!why && strcmp(hex, upd.sha)) why = "The file arrived damaged";
  if (firmware) {
    if (why) { if (ota) esp_ota_abort(ota); }
    else if (esp_ota_end(ota) != ESP_OK || esp_ota_set_boot_partition(to) != ESP_OK) why = "This is not a firmware for the camera board";
  } else if (!why && esp_partition_write(to, 0, first, std::min((int)sizeof(first), (int)upd.size)) != ESP_OK) why = "Writing to the camera board failed";
  return why;
}
static void do_update() {
  busy = true; cool_down();
  for (int i = 0; i < 3; i++) { nowSend("UPD:start"); vTaskDelay(pdMS_TO_TICKS(20)); }
  ESP_LOGW(TAG, "update: %s, %d bytes", upd.kind, (int)upd.size);
  const char *why = download();
  esp_wifi_disconnect(); esp_wifi_set_max_tx_power(44);
  { wifi_config_t none{}; esp_wifi_set_config(WIFI_IF_STA, &none); memset(upd.pass, 0, sizeof(upd.pass)); }        // the password is forgotten again
  if (hbCh >= 1 && hbCh <= 13) { curCh = hbCh; esp_wifi_set_channel(curCh, WIFI_SECOND_CHAN_NONE); }
  for (int i = 0; i < 6; i++) { if (why) nowSend("UPD:fail:%s", why); else nowSend("UPD:ok"); vTaskDelay(pdMS_TO_TICKS(150)); }
  ESP_LOGW(TAG, "update: %s", why ? why : "done, starting again");
  if (!why) esp_restart();
  upd.have = 0; updateReq = false; busy = false;
}

extern "C" void app_main() {
  ESP_ERROR_CHECK(nvs_flash_init());
  {
    nvs_handle_t nh;
    if (nvs_open("fs", NVS_READONLY, &nh) == ESP_OK) {
      int32_t v;
      if (nvs_get_i32(nh, "cx", &v) == ESP_OK) { roiCx = v; }
      if (nvs_get_i32(nh, "cy", &v) == ESP_OK) { roiCy = v; }
      if (nvs_get_i32(nh, "sz", &v) == ESP_OK) { roiSz = v; }
      uint8_t key[32]; size_t n = 32;
      if (nvs_get_blob(nh, "lk", key, &n) == ESP_OK && n == 32) secure.begin(key, esp_fill_random);
      nvs_close(nh);
    }
  }
  xTaskCreate(usb_setup_task, "usb_pairing", 6144, nullptr, 5, nullptr);
  temperature_sensor_config_t tc = TEMPERATURE_SENSOR_CONFIG_DEFAULT(-10, 80);
  if (temperature_sensor_install(&tc, &tsens) == ESP_OK) temperature_sensor_enable(tsens); else tsens = nullptr;
  // Wi-Fi radio only for ESP-NOW (never connects anywhere); it follows the scale board's channel.
  ESP_ERROR_CHECK(esp_netif_init());
  ESP_ERROR_CHECK(esp_event_loop_create_default());
  esp_netif_create_default_wifi_sta();
  wifi_init_config_t wcfg = WIFI_INIT_CONFIG_DEFAULT();
  ESP_ERROR_CHECK(esp_wifi_init(&wcfg));
  ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
  ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
  ESP_ERROR_CHECK(esp_wifi_start());
  esp_wifi_set_max_tx_power(44);                       // 11 dBm: enough for a few centimetres, keeps the board cool
  esp_wifi_set_channel(1, WIFI_SECOND_CHAN_NONE);
  sealLock = xSemaphoreCreateMutex();
  ESP_LOGW(TAG, "link to the scale: %s", secure.on() ? "encrypted" : "not encrypted yet");
  ESP_ERROR_CHECK(esp_now_init());
  esp_now_register_recv_cb(on_recv);
  esp_now_peer_info_t peer{}; memcpy(peer.peer_addr, BCAST, 6); peer.channel = 0; peer.encrypt = false; peer.ifidx = WIFI_IF_STA;
  ESP_ERROR_CHECK(esp_now_add_peer(&peer));
  if (!net_start()) { ESP_LOGE(TAG, "INT8 model not compatible; stop"); while (true) vTaskDelay(pdMS_TO_TICKS(1000)); }
  ESP_LOGW(TAG, "CAMERA READY: waiting for SNAP over ESP-NOW");
  while (true) {
    if (pending) { int id = pendId; pending = false; do_capture(id); }
    if (warmReq) { warmReq = false; if (!busy && !pending) { int64_t a, b; int f; const bool cold = !warmOn; if (warm_up(&a, &b, &f) && cold) nowSend("LOG:camera warmed up (init %d ms, exposure %d ms, %d frames)", (int)a, (int)b, f); lastUse = ms(); } }
    if (coolReq) { coolReq = false; if (!busy && !pending) cool_down(); }
    if (warmOn && !busy && !pending && ms() - lastUse > 12000) { cool_down(); nowSend("LOG:camera asleep again"); }
    if (imgReq) { int id = imgReqId; imgReq = false; send_image(id); }
    if (diagReq) { int id = diagReqId; diagReq = false; send_diag(id); }
    if (roiNew) {
      roiNew = false; const int a = nRoiCx, b = nRoiCy, c = nRoiSz;
      if (a != roiCx || b != roiCy || c != roiSz) {
        roiCx = a; roiCy = b; roiSz = c;
        nvs_handle_t nh;
        if (nvs_open("fs", NVS_READWRITE, &nh) == ESP_OK) { nvs_set_i32(nh, "cx", a); nvs_set_i32(nh, "cy", b); nvs_set_i32(nh, "sz", c); nvs_commit(nh); nvs_close(nh); }
        nowSend("LOG:picture area set to %d,%d size %d", a, b, c);
      }
      nowSend("ROIOK:%d:%d:%d", roiCx, roiCy, roiSz);
    }
    if (healthReq) { healthReq = false; send_health(); }
    if (infoReq) { infoReq = false; send_info(); }
    if (updateReq && !pending) do_update();
    if (!confirmed) {                                 // a new firmware counts only when it hears the scale; otherwise the old one returns
      if (linkOk) { confirmed = true; esp_ota_mark_app_valid_cancel_rollback(); }
      else if (ms() > 5 * 60000) { confirmed = true; esp_ota_img_states_t st; if (esp_ota_get_state_partition(esp_ota_get_running_partition(), &st) == ESP_OK && st == ESP_OTA_IMG_PENDING_VERIFY) esp_ota_mark_app_invalid_rollback_and_reboot(); }
    }
    hop_loop();
    vTaskDelay(2);
  }
}
