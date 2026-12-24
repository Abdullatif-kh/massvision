// MassVision scale board (ESP32-WROOM-32, NodeMCU ESP-32S): HX711 load cell amplifier + ST7735S screen.
//
//   camera board (ESP32-S3) <-- ESP-NOW --> this board <-- HTTPS, REST --> server (cloud, or a gateway in the shop)
//
// * The model runs ON THE CAMERA BOARD. This board weighs, asks the camera "what is it?" and sends the two answers to the server.
//   Prices, sales, statistics and accounts live on the server.
// * One connection is kept open and used for everything. The scale reports when something changes, otherwise only every few seconds:
//   the server says how often (next_ms). The answer already contains the price for the screen and any command (tare, test photo ...).
// * The network runs in its own task on the other core, so weighing never waits for the internet.
// * Without a connection the scale goes on selling with the last prices it got, and delivers those sales later.
// * When the camera is not sure, the reason (and the picture, if the server wants it) goes along.
// Set up once over USB (115200 baud): FS? / FS:CONFIG:{ssid,password,server,token,device_id} / FS:LINK:<key>. The Install page of the app
// does this. FS:LINK gives both boards the same key; from then on they accept only encrypted messages from each other (secure_link.h).
// "freshscale" was the working name of the project; it survives in stored names so older scales keep their calibration.
//
//   bottom -> top : HB:<n>:<ch>  HEALTH?  SNAP:<id>:<q>
//   Updates over the air: the server orders them with a normal command. This board loads its own firmware; for the camera board it passes the
//   order and the Wi-Fi on over the encrypted link (messages: see firmware/camera/main/main.cpp).
//   top -> bottom : HBA:<n>  ACK:<id>  RES:<id>:<classIdx>:<conf permille>:<margin permille>  FAIL:<id>:<why>  HEALTH:...
#include <Adafruit_GFX.h>
#include <Adafruit_ST7735.h>
#include <SPI.h>
#include <HX711.h>
#include <esp_task_wdt.h>
#include <Preferences.h>
#include <WiFi.h>
#include <NetworkClientSecure.h>
#include <esp_wifi.h>
#include <esp_now.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <SD.h>
#include <Update.h>
#include <esp_ota_ops.h>
#include <mbedtls/sha256.h>
#include "icons.h"                                    // product pictures (Google Noto Emoji, 56x56), MassVision icons and the start-up logo
#include "secure_link.h"
#define FW_VERSION "2.2.0"                          // set by tools/version.py
#define FW_NAME "massvision-scale " FW_VERSION

#define TFT_CS   27
#define TFT_DC   26
#define TFT_RST  25
#define SD_CS     5
#define HX_DT    32
#define HX_SCK   33
#include "model_classes.h"


// ---------- event log (sent to the app, also printed on USB) ----------
portMUX_TYPE logMux = portMUX_INITIALIZER_UNLOCKED;
#define LOGN 24
#define LOGW 176
char logQ[LOGN][LOGW]; volatile int logH = 0, logT = 0;
void flog(char lvl, const char* src, const char* fmt, ...) {
  char tmp[152]; va_list a; va_start(a, fmt); vsnprintf(tmp, sizeof(tmp), fmt, a); va_end(a);
  for (char* p = tmp; *p; p++) if (*p == '"' || *p == '\\' || *p == '|' || (unsigned char)*p < 32) *p = ' ';
  Serial.printf("[%c] %s: %s\n", lvl, src, tmp);
  portENTER_CRITICAL(&logMux);
  snprintf(logQ[logH], LOGW, "%c|%s|%s", lvl, src, tmp); logH = (logH + 1) % LOGN; if (logH == logT) logT = (logT + 1) % LOGN;
  portEXIT_CRITICAL(&logMux);
}
int logPeek(char out[][LOGW], int maxN) {
  int n = 0; portENTER_CRITICAL(&logMux);
  for (int t = logT; t != logH && n < maxN; t = (t + 1) % LOGN) strncpy(out[n++], logQ[t], LOGW);
  portEXIT_CRITICAL(&logMux); return n;
}
void logAdvance(int n) { portENTER_CRITICAL(&logMux); while (n-- > 0 && logT != logH) logT = (logT + 1) % LOGN; portEXIT_CRITICAL(&logMux); }

Adafruit_ST7735 tft = Adafruit_ST7735(TFT_CS, TFT_DC, TFT_RST);
HX711 scale;
Preferences prefs;      // "scale": calibration (same keys as the bench firmware, so the old calibration is kept)
Preferences cfgp;       // "freshscale": Wi-Fi + server + token, written by the app over USB

// ---------- weight ----------
long offsetRaw = 0; float factor = 1.0f; bool calibrated = false;
long thrCounts = 2000, stabCounts = 150; unsigned long holdMs = 600;
int maxTries();              // photo attempts per item: Fast 2, Careful 3
bool weighFast = true;       // app setting. fast: lock on the first 3 agreeing readings (+-10-15 g). careful: the original method (steady window, held 0.6 s). Both photograph early.
long win[8]; int winN = 0, winI = 0; long lastAvg = 0; unsigned long lastW = 0, condSince = 0;
long hist[5]; int histN = 0, histI = 0;
bool present = false, stableHeld = false; float gNow = 0; bool streamW = false;
// Weight lock: once the reading has been steady for a moment it is LOCKED. While locked, small noise or slow creep (a gram or two)
// is ignored: the app keeps seeing the same weight and the identification is never restarted. The lock is released only by a real
// change (more than 6 g or 4%) or when the item is removed.
bool locked = false; long lockedAvg = 0, lockedG = 0;
float lockMinG = 0, lockMaxG = 0; unsigned long lockAtMs = 0, lastDriftLog = 0, lastSettleLog = 0, presentSince = 0; bool wasPresent = false;
String cmdBuf;

bool readAvg(int n, long &out) {
  long long s = 0; int c = 0; unsigned long t0 = millis();
  while (c < n && millis() - t0 < 3000) { if (scale.is_ready()) { s += scale.read(); c++; } else delay(5); }
  if (!c) return false; out = (long)(s / c); return true;
}
long lastRaw = 0, range8 = 0; unsigned long rngAt = 0;
long savedOff = 0; unsigned long lastOffSave = 0;     // the slow auto-zero is written to flash now and then, so a restart does not bring back an old tare
// timed measurements requested by the app: kind 1 = average (for calibration samples), kind 2 = learn noise
struct Meas { bool on = false; int kind = 0; unsigned long t0 = 0, dur = 0; int n = 0; long cmdId = 0; } meas;
long msamp[320];
void cmdDone(long id, bool ok, const char* data, const char* err);
void logLockEnd(const char* why) {
  flog('I', "scale", "Weight lock ended (%s) after %lu s: locked at %ld g, seen %.1f to %.1f g", why, (millis() - lockAtMs) / 1000, lockedG, lockMinG, lockMaxG);
}
bool lastReadings(int k, long &lo, long &hi, long &mean) {       // min / max / mean of the newest k raw readings
  if (winN < k) return false;
  long long s = 0; lo = hi = win[(winI + 7) % 8];
  for (int j = 0; j < k; j++) { long v = win[(winI + 7 - j) % 8]; s += v; if (v < lo) lo = v; if (v > hi) hi = v; }
  mean = (long)(s / k); return true;
}
void sampleWeight() {
  if (!scale.is_ready()) return;
  lastW = millis();
  long raw = scale.read(); lastRaw = raw;
  hist[histI] = raw; histI = (histI + 1) % 5; if (histN < 5) histN++;
  long long s = 0; for (int i = 0; i < histN; i++) s += hist[i];
  long avg = (long)(s / histN); lastAvg = avg;
  gNow = (float)(avg - offsetRaw) / factor;
  win[winI] = raw; winI = (winI + 1) % 8; if (winN < 8) winN++;
  long mn = win[0], mx = win[0];
  for (int i = 1; i < winN; i++) { if (win[i] < mn) mn = win[i]; if (win[i] > mx) mx = win[i]; }
  range8 = mx - mn;
  if (meas.on && meas.n < 320) msamp[meas.n++] = raw;
  present = labs(avg - offsetRaw) > thrCounts;
  unsigned long now = millis();
  bool quietTight = winN >= 6 && (mx - mn) < stabCounts;
  if (present && !wasPresent) { presentSince = now; lastSettleLog = 0; flog('I', "scale", "Item placed: %.1f g", gNow); }
  if (!present && wasPresent) { if (locked) logLockEnd("item removed"); else flog('I', "scale", "Item removed before the weight settled"); }
  wasPresent = present;
  if (!present) { locked = false; condSince = 0; stableHeld = false; }
  else if (!calibrated) {                                   // before calibration: plain stability test
    if (quietTight) { if (!condSince) condSince = now; stableHeld = (now - condSince >= holdMs); } else { condSince = 0; stableHeld = false; }
  } else if (locked) {
    // generous release: a real change is more than 10 g or 6% of the weight (small loads and big loads both work)
    long release = (long)((weighFast ? max(20.0f, 0.08f * (float)lockedG) : max(10.0f, 0.06f * (float)lockedG)) * fabsf(factor));   // fast: only a clearly different weight counts as a change
    if (gNow < lockMinG) lockMinG = gNow;
    if (gNow > lockMaxG) lockMaxG = gNow;
    if (fabsf(gNow - (float)lockedG) >= 2.0f && now - lastDriftLog > 5000) { lastDriftLog = now; flog('I', "scale", "Weight moving but ignored: now %.1f g, locked at %ld g (seen %.1f to %.1f g)", gNow, lockedG, lockMinG, lockMaxG); }
    if (labs(avg - lockedAvg) > release) { logLockEnd("weight changed"); locked = false; condSince = 0; stableHeld = false; flog('I', "scale", "Weight changed to %.1f g: weighing again", gNow); }
  } else {
    float ga = fabsf(gNow), fa = fabsf(factor);
    bool doLock = false; long lockMean = 0; const char* how = "";
    if (weighFast) {
      // FAST: do not wait for the load cell to stop ringing. The last 3 readings (0.3 s) only have to agree within 12 g / 5 %; their average is the weight.
      // If the item keeps swinging, 1.2 s after it landed the last 4 readings within 30 g / 12 % are averaged instead.
      // (made safer: 4 agreeing readings within 10 g / 4 % after 0.4 s, or 5 readings within 25 g / 10 % after 1.4 s; a clearly different weight is needed to unlock)
      long lo3, hi3, m3, lo4, hi4, m4;
      long tol3 = (long)(max(10.0f, 0.04f * ga) * fa), tol4 = (long)(max(25.0f, 0.10f * ga) * fa), tolL = (long)(max(14.0f, 0.06f * ga) * fa);
      if (winN >= 4 && (now - presentSince) >= 400 && lastReadings(4, lo3, hi3, m3) && (hi3 - lo3) < tol3) { doLock = true; lockMean = m3; how = "fast"; }
      else if (winN >= 5 && (now - presentSince) >= 1400 && lastReadings(5, lo4, hi4, m4) && (hi4 - lo4) < tolL) { doLock = true; lockMean = m4; how = "late"; }       // measured: a swinging item settles to within 3 g after ~1.5 s, so the late lock first asks for a tighter 5-reading agreement
      else if (winN >= 5 && (now - presentSince) >= 2600 && lastReadings(5, lo4, hi4, m4) && (hi4 - lo4) < tol4) { doLock = true; lockMean = m4; how = "late"; }
    } else {
      // CAREFUL: the original method - the last readings must agree within 6 g / 3 % and stay that way for 0.6 s.
      long entry = max(stabCounts, (long)(max(6.0f, 0.03f * ga) * fa));
      bool quiet = winN >= 6 && (mx - mn) < entry;
      if (quiet) { if (!condSince) condSince = now; if (now - condSince >= holdMs) { long wsum = 0; for (int i = 0; i < winN; i++) wsum += win[i]; doLock = true; lockMean = wsum / winN; how = "steady"; } }
      else condSince = 0;
    }
    if (now - lastSettleLog > 1500) { lastSettleLog = now; flog('I', "scale", "Weighing (%s): %.1f g, spread %.1f g", weighFast ? "fast" : "careful", gNow, (float)(mx - mn) / fa); }
    if (doLock) {
      lockedAvg = lockMean; lockedG = lroundf((float)(lockedAvg - offsetRaw) / factor); locked = true;
      lockMinG = lockMaxG = gNow; lockAtMs = now; lastDriftLog = now;
      flog('I', "scale", "PERF lock: weight locked at %ld g, %lu ms after the item was placed (%s)", lockedG, now - presentSince, how);
    } else stableHeld = false;
  }
  if (locked) stableHeld = true;
  if (!present && quietTight) {
    long d = avg - offsetRaw; offsetRaw += (d > 0 ? 1 : d < 0 ? -1 : 0) * (1 + labs(d) / 50);   // slow auto-zero when empty
    if (labs(offsetRaw - savedOff) > 150 && now - lastOffSave > 600000UL) { prefs.putLong("off", offsetRaw); savedOff = offsetRaw; lastOffSave = now; }
  }
  if (streamW) Serial.printf("{\"ev\":\"w\",\"raw\":%ld,\"avg\":%ld,\"g\":%.2f,\"cal\":%s}\n", raw, avg, gNow, calibrated ? "true" : "false");
}
void resetWindows() { histN = 0; histI = 0; winN = 0; condSince = 0; stableHeld = false; locked = false; }
float shownG() { return locked ? (float)lockedG : gNow; }
int maxTries() { return weighFast ? 2 : 3; }
void measLoop() {
  if (!meas.on || millis() - meas.t0 < meas.dur) return;
  meas.on = false; int n = meas.n; char out[260];
  if (n < 3) { cmdDone(meas.cmdId, false, "", "The weight sensor gave almost no readings: check the HX711 wiring"); return; }
  double sum = 0; long mn = msamp[0], mx = msamp[0];
  for (int i = 0; i < n; i++) { sum += msamp[i]; if (msamp[i] < mn) mn = msamp[i]; if (msamp[i] > mx) mx = msamp[i]; }
  double mean = sum / n, v = 0; for (int i = 0; i < n; i++) v += (msamp[i] - mean) * (msamp[i] - mean);
  double sd = sqrt(v / n); long p2p = mx - mn;
  if (meas.kind == 1) {
    snprintf(out, sizeof(out), "{\"mean\":%.1f,\"delta\":%.1f,\"sd\":%.2f,\"p2p\":%ld,\"n\":%d}", mean, mean - offsetRaw, sd, p2p, n);
    cmdDone(meas.cmdId, true, out, "");
  } else {
    long r8 = 0; for (int i = 0; i + 8 <= n; i++) { long a = msamp[i], b = msamp[i]; for (int k = 1; k < 8; k++) { if (msamp[i + k] < a) a = msamp[i + k]; if (msamp[i + k] > b) b = msamp[i + k]; } if (b - a > r8) r8 = b - a; }
    int t = n / 3; double f = 0, l = 0; for (int i = 0; i < t; i++) { f += msamp[i]; l += msamp[n - 1 - i]; }
    double drift = t ? fabs(l / t - f / t) : 0;
    stabCounts = max(80L, (long)(1.5 * r8)); thrCounts = max(300L, 4 * p2p); prefs.putLong("stab", stabCounts); prefs.putLong("thr", thrCounts);
    snprintf(out, sizeof(out), "{\"mean\":%.1f,\"sd\":%.2f,\"p2p\":%ld,\"r8\":%ld,\"drift\":%.1f,\"stab\":%ld,\"thr\":%ld,\"n\":%d}", mean, sd, p2p, r8, drift, stabCounts, thrCounts, n);
    flog('I', "scale", "Noise learned: +-%ld raw, detect at %ld, stable under %ld", p2p / 2, thrCounts, stabCounts);
    cmdDone(meas.cmdId, true, out, "");
  }
}
String lastErr;
bool doTare() {
  long a; if (!readAvg(10, a)) { lastErr = "The weight sensor is not answering: check the HX711 wiring"; Serial.println("FS:ERROR:HX711 not ready"); return false; }
  offsetRaw = a; prefs.putLong("off", offsetRaw); savedOff = offsetRaw; resetWindows();
  Serial.printf("{\"ev\":\"tare\",\"ok\":true,\"offset\":%ld}\n", offsetRaw); flog('I', "scale", "Tared (offset %ld)", offsetRaw); return true;
}
bool doCal(float grams) {
  if (grams <= 0) { lastErr = "The known weight must be above 0 g"; Serial.println("FS:ERROR:grams must be > 0"); return false; }
  long a; if (!readAvg(10, a)) { lastErr = "The weight sensor is not answering: check the HX711 wiring"; Serial.println("FS:ERROR:HX711 not ready"); return false; }
  long diff = a - offsetRaw;
  if (labs(diff) < 500) { lastErr = "No weight detected: press Tare with the platform empty, then place the known weight"; Serial.println("FS:ERROR:no weight detected (tare first, then place the known weight)"); return false; }
  factor = (float)diff / grams; calibrated = true;
  prefs.putFloat("fac", factor); prefs.putBool("cal", true); resetWindows();
  Serial.printf("{\"ev\":\"cal\",\"ok\":true,\"factor\":%.4f}\n", factor); flog('I', "scale", "Calibrated with %.0f g (factor %.2f)", grams, factor); return true;
}

// ---------- state shared with the app ----------
String wifiSsid, wifiPass, serverUrl, devToken, devId;
// Every network the scale has been set up on is remembered (with the server address to use there). It joins whichever is in range.
#define MAXNETS 4
struct Net { String ssid, pass, srv; } nets[MAXNETS]; int nNets = 0, activeNet = -1, avoidNet = -1; unsigned long srvDownSince = 0;
void saveNets() {
  cfgp.putInt("nn", nNets);
  for (int i = 0; i < nNets; i++) { String k = "n" + String(i); cfgp.putString((k + "s").c_str(), nets[i].ssid); cfgp.putString((k + "p").c_str(), nets[i].pass); cfgp.putString((k + "v").c_str(), nets[i].srv); }
}
void loadNets() {
  nNets = cfgp.getInt("nn", 0);
  if (nNets == 0) {                                   // first start of this firmware: keep the single network the older firmware stored
    String s = cfgp.getString("ssid", "");
    if (s.length()) { nets[0].ssid = s; nets[0].pass = cfgp.getString("pass", ""); nets[0].srv = cfgp.getString("server", ""); nNets = 1; saveNets(); }
    return;
  }
  if (nNets > MAXNETS) nNets = MAXNETS;
  for (int i = 0; i < nNets; i++) { String k = "n" + String(i); nets[i].ssid = cfgp.getString((k + "s").c_str(), ""); nets[i].pass = cfgp.getString((k + "p").c_str(), ""); nets[i].srv = cfgp.getString((k + "v").c_str(), ""); }
}
void useNet(int j) { activeNet = j; wifiSsid = nets[j].ssid; wifiPass = nets[j].pass; serverUrl = nets[j].srv; }
void addNet(const String& ssid, const String& pass, const String& srv) {
  int j = -1; for (int i = 0; i < nNets; i++) if (nets[i].ssid == ssid) j = i;
  if (j < 0) { if (nNets < MAXNETS) j = nNets++; else { for (int i = 1; i < MAXNETS; i++) nets[i - 1] = nets[i]; j = MAXNETS - 1; } }
  nets[j].ssid = ssid; nets[j].pass = pass; nets[j].srv = srv; saveNets();
}
String netNames() { String o; for (int i = 0; i < nNets; i++) { if (i) o += ", "; o += nets[i].ssid; } return o; }
String srvSession, srvProduct, srvName, srvPrice, srvTotal, srvSource;
long srvWeightG = 0; float srvConf = 0; bool srvOk = false, srvSeen = false; int srvLastCode = 0;
unsigned long lastPost = 0, srvFailUntil = 0;

// ---------- ESP-NOW link to the camera board ----------
uint8_t BCAST[6] = {0xFF,0xFF,0xFF,0xFF,0xFF,0xFF};
volatile unsigned long lastAlive = 0; volatile bool gotAck = false, gotRes = false, gotFail = false, gotHealth = false;
volatile int resTag = -1;                              // first four digits of the SHA-256 of the model that gave the result (-1: an older camera firmware)
volatile int ackRx = -1, resRx = -1, resIdx = -1, resConf = 0, resMargin = 0, failRx = -1;
char failWhy[24]; char healthMsg[64];
bool linkUp = false; int homeCh = 1; uint32_t hbSeq = 0; unsigned long lastHbSent = 0;
int camTempX10 = 0, camUp = 0, camHeap = 0, camPsram = 0, camCpu = 0, camCh = 0; bool camHealthOk = false; unsigned long healthAt = 0, healthReqAt = 0; bool healthWait = false;
long healthCmdId = 0;
int roiCx = 320, roiCy = 240, roiSz = 480; bool roiAcked = false; unsigned long roiTx = 0;

struct CamTm { volatile bool have = false; int id = -1, init = 0, settle = 0, frames = 0, grab = 0, decode = 0, deinit = 0, prep = 0, invoke = 0, total = 0; } camTm;
long perfAckMs = -1;
bool perfPending = false; int perfSnapId = 0, perfTry = 0; unsigned long perfSnapAt = 0, perfResAt = 0, perfDeadline = 0;
// statistics the camera measured on its last picture (sent right before the result)
struct Diag { volatile bool have = false; int id = -1, mean = 0, std = 0, sharp = 0, idx[3] = {-1,-1,-1}, conf[3] = {0,0,0}, inferMs = 0, camMs = 0, jpgLen = 0; } diag;
// picture transfer from the camera (only when a shot failed or the app asked for a test photo)
enum { IMG_IDLE, IMG_REQ, IMG_HDR, IMG_RECV, IMG_UPLOAD };
#define IMG_CAP 54200
volatile int imgState = IMG_IDLE; uint8_t* imgBuf = nullptr; volatile int imgId = -1, imgLen = 0, imgN = 0, imgGot = 0; volatile bool imgNone = false;
uint8_t seen[40]; unsigned long imgLastTx = 0, imgLastRx = 0, imgT0 = 0; int imgTx = 0; String imgDiagId;
long testCmdId = 0; String testDiagId;

// The model on the camera board, as it introduced itself. Older camera firmware does not: then the list compiled into this firmware counts.
#define MAXCLS 24
char camLabel[MAXCLS][64], camModel[65] = "", camFw[24] = ""; volatile uint32_t camNamesHave = 0; volatile int camNames = 0; bool camInfoAsk = true; unsigned long camInfoTx = 0; int camInfoTries = 0;
bool camInfoOk() { return camNames > 0 && camNamesHave == (1UL << camNames) - 1; }
bool ownList() { return resTag < 0; }                    // results come without a tag: built-in model, built-in names
bool camListFits() { if (!camInfoOk()) return false; char four[5]; memcpy(four, camModel, 4); four[4] = 0; return (int)strtol(four, nullptr, 16) == resTag; }
const char* labelOf(int i) {                              // never the name of another model: "?" is refused by the server and not sold here
  if (ownList()) return i >= 0 && i < NCLS ? kNames[i] : "?";
  if (camListFits()) return i >= 0 && i < camNames ? camLabel[i] : "?";
  camInfoAsk = true; camInfoTries = 0; return "?";
}
const char* modelSha() { return !ownList() && camListFits() ? camModel : MODEL_SHA256; }
volatile int updStep = 0, updEvent = 0, updPct = 0; char updWhy[100] = "";    // an update that is under way: 1..3 camera board, 9 this board
SecureLink secure; SemaphoreHandle_t sealLock = nullptr;
void linkSend(const void* m, size_t n) {
  if (!secure.on()) { esp_now_send(BCAST, (const uint8_t*)m, n); return; }
  uint8_t p[SecureLink::kMaxPacket]; xSemaphoreTake(sealLock, portMAX_DELAY); size_t k = secure.seal(m, n, p); xSemaphoreGive(sealLock);
  if (k) esp_now_send(BCAST, p, k);
}
void nowSend(const char* fmt, ...) {
  char m[64]; va_list a; va_start(a, fmt); vsnprintf(m, sizeof(m), fmt, a); va_end(a);
  linkSend(m, strlen(m));
}
void onRecv(const esp_now_recv_info_t* info, const uint8_t* data, int len) {
  if (secure.on()) {                                       // only messages encrypted with our key, each of them once
    static uint8_t text[SecureLink::kMaxPacket]; size_t n;   // static: this runs on the small stack of the Wi-Fi task
    SecureLink::Result r = secure.open(data, len, text, n);
    if (r == SecureLink::GREET) { static unsigned long last = 0; if (millis() - last > 100) { last = millis(); linkSend("", 0); } }
    if (r != SecureLink::MESSAGE) return;
    data = text; len = (int)n;
  }
  lastAlive = millis();
  if (len >= 5 && data[0] == 0xD1) {                       // picture chunk: 0xD1, id, seq lo, seq hi, payload
    int id = data[1], seq = data[2] | (data[3] << 8), pl = len - 4;
    if (imgState != IMG_RECV || !imgBuf || id != (imgId & 0xFF) || seq >= imgN || pl > 200 || seq * 200 + pl > IMG_CAP) return;
    if (!(seen[seq >> 3] & (1 << (seq & 7)))) { memcpy(imgBuf + seq * 200, data + 4, pl); seen[seq >> 3] |= (1 << (seq & 7)); imgGot++; }
    char k[24]; snprintf(k, sizeof(k), "K:%d:%d", id, seq); linkSend(k, strlen(k));
    imgLastRx = millis(); return;
  }
  char b[160]; int n = len < 159 ? len : 159; memcpy(b, data, n); b[n] = 0;
  if (!strncmp(b, "ACK:", 4)) { ackRx = atoi(b + 4); gotAck = true; }
  else if (!strncmp(b, "RES:", 4)) {
    int id = 0, ix = 0, c = 0, m = 0; unsigned tag = 0; const int parts = sscanf(b + 4, "%d:%d:%d:%d:%4x", &id, &ix, &c, &m, &tag);
    resTag = parts == 5 ? (int)tag : -1; resRx = id; resIdx = ix; resConf = c; resMargin = m; gotRes = true;
  }
  else if (!strncmp(b, "FAIL:", 5)) { failRx = atoi(b + 5); const char* p = strchr(b + 5, ':'); strncpy(failWhy, p ? p + 1 : "?", 23); failWhy[23] = 0; gotFail = true; }
  else if (!strncmp(b, "DIAG:", 5)) {
    int id, me, sd, sh, i1, c1, i2, c2, i3, c3, im, cm, jl;
    if (sscanf(b + 5, "%d:%d:%d:%d:%d:%d:%d:%d:%d:%d:%d:%d:%d", &id, &me, &sd, &sh, &i1, &c1, &i2, &c2, &i3, &c3, &im, &cm, &jl) == 13) {
      diag.id = id; diag.mean = me; diag.std = sd; diag.sharp = sh; diag.idx[0] = i1; diag.conf[0] = c1; diag.idx[1] = i2; diag.conf[1] = c2; diag.idx[2] = i3; diag.conf[2] = c3;
      diag.inferMs = im; diag.camMs = cm; diag.jpgLen = jl; diag.have = true;
    }
  }
  else if (!strncmp(b, "TIME:", 5)) {
    int id, a, bb, c, d, e, f, g, h, t;
    if (sscanf(b + 5, "%d:%d:%d:%d:%d:%d:%d:%d:%d:%d", &id, &a, &bb, &c, &d, &e, &f, &g, &h, &t) == 10) { camTm.id = id; camTm.init = a; camTm.settle = bb; camTm.frames = c; camTm.grab = d; camTm.decode = e; camTm.deinit = f; camTm.prep = g; camTm.invoke = h; camTm.total = t; camTm.have = true; }
  }
  else if (!strncmp(b, "IMG:", 4)) {
    int id = 0, w = 0, h = 0, cn = 0, cm = 0; unsigned ln = 0; sscanf(b + 4, "%d:%u:%d:%d:%d:%d", &id, &ln, &w, &h, &cn, &cm);
    if (imgState == IMG_HDR && id == imgId) {
      if (cn <= 0 || cn * 200 > IMG_CAP + 200 || ln > (unsigned)IMG_CAP) imgNone = true;
      else { memset(seen, 0, sizeof(seen)); imgGot = 0; imgLen = ln; imgN = cn; imgLastRx = millis(); imgState = IMG_RECV; }
    }
  }
  else if (!strncmp(b, "ROIOK:", 6)) { int a = 0, bb = 0, c2 = 0; sscanf(b + 6, "%d:%d:%d", &a, &bb, &c2); if (a == roiCx && bb == roiCy && c2 == roiSz) roiAcked = true; }
  else if (!strncmp(b, "NOIMG:", 6)) { if (atoi(b + 6) == imgId) imgNone = true; }
  else if (!strncmp(b, "MODEL:", 6)) {
    int count = 0; char fw[24], sha[65];
    if (sscanf(b + 6, "%d:%23[^:]:%64[0-9a-f]", &count, fw, sha) == 3 && strlen(sha) == 64 && count > 0 && count <= MAXCLS) {
      if (strcmp(sha, camModel) || count != camNames) { camNamesHave = 0; memcpy(camModel, sha, 65); camNames = count; }
      memcpy(camFw, fw, 24);
    }
  }
  else if (!strncmp(b, "LBL:", 4)) { int i = atoi(b + 4); const char* p = strchr(b + 4, ':'); if (p && i >= 0 && i < camNames) { snprintf(camLabel[i], sizeof(camLabel[0]), "%s", p + 1); camNamesHave = camNamesHave | (1UL << i); } }
  else if (!strncmp(b, "UPD:", 4)) {
    if (!strncmp(b + 4, "p:", 2)) updPct = atoi(b + 6); else if (!strcmp(b + 4, "ok")) updEvent = 2; else if (!strncmp(b + 4, "fail:", 5)) { snprintf(updWhy, sizeof(updWhy), "%s", b + 9); updEvent = 3; } else if (!updEvent) updEvent = 1;
  }
  else if (!strncmp(b, "LOG:", 4)) flog('I', "cam", "%s", b + 4);
  else if (!strncmp(b, "HEALTH:", 7)) { strncpy(healthMsg, b + 7, 63); healthMsg[63] = 0; gotHealth = true; }
}
void linkInit() {
  uint8_t key[32]; sealLock = xSemaphoreCreateMutex();
  if (cfgp.getBytes("lk", key, 32) == 32) secure.begin(key, esp_fill_random);
  flog(secure.on() ? 'I' : 'W', "scale", secure.on() ? "Link to the camera is encrypted" : "Link to the camera is not encrypted yet: use 'Link the boards' on the Install page");
  esp_wifi_set_channel(1, WIFI_SECOND_CHAN_NONE);
  if (esp_now_init() != ESP_OK) { Serial.println("{\"ev\":\"link\",\"ok\":false,\"err\":\"esp-now init failed\"}"); flog('E', "scale", "Wireless link to the camera could not start"); return; }
  esp_now_register_recv_cb(onRecv);
  esp_now_peer_info_t p; memset(&p, 0, sizeof(p));
  memcpy(p.peer_addr, BCAST, 6); p.channel = 0; p.encrypt = false; p.ifidx = WIFI_IF_STA;
  esp_now_add_peer(&p);
}
void cmdDone(long id, bool ok, const char* data, const char* err);
bool scanBusy = false; bool wifiWanted = true; unsigned long lastWifiTry = 0;
int preferNet = -1; unsigned long switchAt = 0;                 // 'switch to this saved network' requested from the app
void superviseLink() {
  unsigned long now = millis();
  if (secure.met()) lastHbSent = now - 1000;                // the camera has just started: greet it now, before it moves to another channel
  if (now - lastHbSent >= 1000) { lastHbSent = now; if (!scanBusy) homeCh = WiFi.channel(); nowSend("HB:%lu:%d", (unsigned long)++hbSeq, homeCh); }
  bool up = lastAlive && (now - lastAlive < 4500);
  if (up != linkUp) { linkUp = up; if (up) { roiAcked = false; camInfoAsk = true; camInfoTries = 0; } Serial.printf("{\"ev\":\"linkstate\",\"up\":%s,\"ch\":%d}\n", up ? "true" : "false", WiFi.channel()); flog(up ? 'I' : 'W', "scale", up ? "Camera board linked (channel %d)" : "Camera link lost (channel %d)", WiFi.channel()); }
  if (linkUp && !roiAcked && now - roiTx > 1500) { roiTx = now; nowSend("ROI:%d:%d:%d", roiCx, roiCy, roiSz); }
  if (linkUp && camInfoAsk && now - camInfoTx > 1500) {            // who are you, and what does your model know? Older firmware stays silent.
    if (camInfoTries && camInfoOk() && camInfoTries < 90) { camInfoAsk = false; flog('I', "scale", "Camera board %s knows %d names (model %.8s)", camFw, (int)camNames, camModel); }
    else if (camInfoTries >= 8) camInfoAsk = false;
    else { if (!camInfoTries) camNamesHave = 0; camInfoTries++; camInfoTx = now; nowSend("INFO?"); }
  }
  if (healthCmdId && !linkUp) { cmdDone(healthCmdId, true, "{\"ok\":false}", ""); healthCmdId = 0; }
  if (now - healthAt > 20000 && !healthWait && linkUp) { healthAt = now; healthWait = true; healthReqAt = now; gotHealth = false; nowSend("HEALTH?"); }
  if (healthWait && (gotHealth || now - healthReqAt > 1500)) {
    healthWait = false;
    if (gotHealth) { int t = 0, h = 0, p = 0, u = 0, li = 0, lo = 0, cp = 0, ch = 0; sscanf(healthMsg, "%d:%d:%d:%d:%d:%d:%d:%d", &t, &h, &p, &u, &li, &lo, &cp, &ch);
      camTempX10 = t; camUp = u; camHeap = h; camPsram = p; camCpu = cp; camCh = ch; camHealthOk = true; gotHealth = false; }
    else camHealthOk = false;
    if (healthCmdId) {
      char o[200];
      if (camHealthOk) snprintf(o, sizeof(o), "{\"ok\":true,\"temp\":%.1f,\"heap\":%d,\"psram\":%d,\"up\":%d,\"cpu\":%d,\"ch\":%d}", camTempX10 / 10.0, camHeap, camPsram, camUp, camCpu, camCh);
      else snprintf(o, sizeof(o), "{\"ok\":false}");
      cmdDone(healthCmdId, true, o, ""); healthCmdId = 0;
    }
  }
}

// ---------- camera trigger ----------
bool snapBusy = false, ackSeen = false; int snapId = 0, snapTries = 0, snapSent = 0; String snapSession; unsigned long snapAt = 0, lastSendAt = 0, nextSnapAt = 0;
bool resultPending = false; int pendIdx = 0, pendConf = 0, pendMargin = 0; String pendSession; int pendSnap = 0; unsigned long diagDeadline = 0, pendSince = 0;
String failShort;                                    // short reason shown on the little screen after a failed attempt
// a shot report (failure, or test photo) waiting to be sent to the app
struct ShotP { bool have = false; bool ok = false; char kind[10]; char err[24]; int snapId = 0; int idx = -1, conf = 0, margin = 0; String session; unsigned long since = 0; } shotP;
int snapQ = 0; bool testRaw = false;
unsigned long lastWarm = 0; bool bonusUsed = false;
void noteTime(unsigned long ep);                    // stand-alone memory, defined after syncPrices
bool autoOn = true;                                   // the app pauses automatic recognition while photos are being taken for teaching/tests
void startSnap() {
  snapId++; snapBusy = true; ackSeen = false; snapSent = 1; snapAt = lastSendAt = millis(); gotAck = gotRes = gotFail = false; diag.have = false;
  snapTries++; perfAckMs = -1; nowSend("SNAP:%d:%d", snapId, snapQ);
  Serial.printf("{\"ev\":\"trig\",\"id\":%d,\"g\":%.1f,\"try\":%d}\n", snapId, gNow, snapTries);
  flog('I', "scale", "Asking the camera for a picture (attempt %d, %.1f g, session %.4s)", snapTries, shownG(), snapSession.c_str());
}
String priceTab;            // "apple=9.00;banana=7.00;..." synced from the app, used when there is no connection
bool locHave = false; String locName, locPrice, locTotal; float locConf = 0; long locG = 0;
String priceFor(const char* label) {
  String id = label; id.replace(" ", "-"); String key = id + "=";
  int i = priceTab.startsWith(key) ? 0 : priceTab.indexOf(";" + key); if (i < 0) return "";
  if (i > 0) i++; int a = i + key.length(); int e = priceTab.indexOf(';', a); return priceTab.substring(a, e < 0 ? priceTab.length() : e);
}
String reasonShort(bool camFail, const char* err, int conf, int margin) {
  if (camFail) {
    if (!strcmp(err, "init")) return "Camera error"; if (!strcmp(err, "grab")) return "No picture"; if (!strcmp(err, "decode")) return "Bad picture";
    if (!strcmp(err, "timeout") || !strncmp(err, "no reply", 8)) return "Camera silent"; return "Camera error";
  }
  if (diag.have && diag.id == snapId) {
    if (diag.mean < 40) return "Too dark"; if (diag.mean > 220) return "Too bright"; if (diag.std < 14) return "Flat picture"; if (diag.sharp < 30) return "Blurry";
  }
  if (conf < 700) return "Low match " + String(conf / 10) + "%"; if (margin < 100) return "Unclear"; return "Unknown item";
}
void queueShot(const char* kind, bool ok, const char* err) {
  shotP.have = true; shotP.ok = ok; strncpy(shotP.kind, kind, 9); shotP.kind[9] = 0; strncpy(shotP.err, err, 23); shotP.err[23] = 0;
  shotP.since = millis(); shotP.snapId = snapId; shotP.idx = ok ? resIdx : -1; shotP.conf = ok ? resConf : 0; shotP.margin = ok ? resMargin : 0; shotP.session = snapSession;
  diagDeadline = millis() + 450; if (!(diag.have && diag.id == snapId)) nowSend("DIAG?:%d", snapId);
}
void perfLoop() {                                     // one line per camera attempt: where did the time go?
  if (!perfPending) return;
  bool have = camTm.have && camTm.id == perfSnapId;
  if (!have && millis() < perfDeadline) return;
  perfPending = false;
  if (have) flog('I', "scale", "PERF cam snap=%d try=%d init=%d settle=%d frames=%d grab=%d decode=%d prep=%d invoke=%d camTotal=%d ack=%ld link=%ld", perfSnapId, perfTry,
                 camTm.init, camTm.settle, camTm.frames, camTm.grab, camTm.decode, camTm.prep, camTm.invoke, camTm.total, perfAckMs, (long)(perfResAt - perfSnapAt) - camTm.total);
  else flog('W', "scale", "PERF cam snap=%d: the camera sent no stage timings; SNAP to RES took %lu ms", perfSnapId, perfResAt - perfSnapAt);
}
void warmLoop() {                                     // wake the camera as soon as an item is on the platform: init + exposure happen while the weight settles
  static bool wasWant = false;
  bool want = linkUp && calibrated && autoOn && present && !srvProduct.length() && snapTries < maxTries() && !locHave && !testCmdId;
  if (want && (millis() - lastWarm > 7000 || !lastWarm)) { lastWarm = millis(); nowSend("WARM:1"); }
  if (!want && wasWant && !present) nowSend("COOL:1");
  wasWant = want;
}
void maybeSnap() {
  if (!present) { bonusUsed = false; locHave = false; if (!snapBusy && !resultPending && !srvSession.length()) { snapTries = 0; snapSession = ""; } }
  // Both modes: photograph as soon as the hand has gone (fast 0.4 s, careful 1 s after the item arrived) while the weight is still settling; the result
  // is held until the weight is locked and the app has opened the sale (sendResult), so the picture and the weighing run in parallel.
  if (updStep) return;
  const bool early = present && !stableHeld && srvOk && millis() - presentSince >= (weighFast ? 400UL : 1000UL);   // fast: 0.4 s after landing, careful: 1 s
  if (!autoOn || snapBusy || resultPending || shotP.have || imgState != IMG_IDLE || testCmdId || !calibrated || !linkUp || !(stableHeld || early)) return;
  if (srvOk) {
    if (srvProduct.length()) return;
    if (!srvSession.length()) { if (!early) { snapTries = 0; snapSession = ""; return; } if (snapSession != "early") { snapSession = "early"; snapTries = 0; } }
    else if (snapSession != "early" && srvSession != snapSession) { snapSession = srvSession; snapTries = 0; }
  } else {
    if (locHave) return;
    if (snapSession != "offline") { snapSession = "offline"; snapTries = 0; }
  }
  if (snapTries >= maxTries() || millis() < nextSnapAt) return;
  snapQ = 0; testRaw = false;
  startSnap();
}
void snapLoop() {
  if (!snapBusy) { gotAck = gotRes = gotFail = false; return; }
  unsigned long now = millis();
  if (gotAck) { gotAck = false; if (ackRx == snapId && !ackSeen) { ackSeen = true; perfAckMs = (long)(now - snapAt); } }
  if (gotRes && resRx == snapId) {
    gotRes = false; snapBusy = false; nextSnapAt = now + 300;
    const char* lb = labelOf(resIdx);
    perfPending = true; perfSnapId = snapId; perfTry = snapTries; perfSnapAt = snapAt; perfResAt = now; perfDeadline = now + 900;
    Serial.printf("{\"ev\":\"snapres\",\"id\":%d,\"ok\":true,\"label\":\"%s\",\"conf\":%.3f,\"margin\":%.3f,\"ms\":%lu}\n", snapId, lb, resConf / 1000.0, resMargin / 1000.0, now - snapAt);
    flog('I', "scale", "Camera says %s %d%% (margin %d%%) in %lu ms", lb, resConf / 10, resMargin / 10, now - snapAt);
    if (!testCmdId && !bonusUsed && snapTries == 1 && !strcmp(labelOf(resIdx), "other")) { bonusUsed = true; snapTries = 0; flog('I', "scale", "First picture said 'other' (often a hand over the item): one extra attempt allowed"); }
    failShort = (!testRaw && (resConf < 700 || resMargin < 100)) ? reasonShort(false, "", resConf, resMargin) : "";
    if (testCmdId) queueShot("test", true, "");
    else { pendIdx = resIdx; pendConf = resConf; pendMargin = resMargin; pendSession = snapSession; pendSnap = snapId; resultPending = true; pendSince = now; diagDeadline = now + 450; if (!(diag.have && diag.id == snapId)) nowSend("DIAG?:%d", snapId); }
    return;
  }
  if (gotFail && failRx == snapId) {
    gotFail = false; snapBusy = false; nextSnapAt = now + 800;
    Serial.printf("{\"ev\":\"snapres\",\"id\":%d,\"ok\":false,\"err\":\"%s\"}\n", snapId, failWhy);
    flog('W', "scale", "The camera could not take the picture: %s", failWhy);
    failShort = reasonShort(true, failWhy, 0, 0);
    queueShot(testCmdId ? "test" : "failure", false, failWhy); return;
  }
  if (!ackSeen && snapSent < 4 && now - lastSendAt > 600) { nowSend("SNAP:%d:%d", snapId, snapQ); snapSent++; lastSendAt = now; }
  if (now - snapAt > 12000) {
    snapBusy = false; nextSnapAt = now + 800; const char* why = ackSeen ? "timeout" : "no reply from camera";
    Serial.printf("{\"ev\":\"snapres\",\"id\":%d,\"ok\":false,\"err\":\"%s\"}\n", snapId, why);
    flog('W', "scale", "The camera did not finish: %s", why);
    failShort = reasonShort(true, why, 0, 0); queueShot(testCmdId ? "test" : "failure", false, why);
  }
}

// ---------- Wi-Fi / HTTP (app) ----------
// https:// works with any server that has a normal (public) certificate. Plain http:// is only accepted inside the shop's own network
// (a gateway or a laptop), because the scale's token would be readable on the way.
bool serverAllowed(const String& u) {
  if (u.startsWith("https://")) return u.length() > 11;
  if (!u.startsWith("http://")) return false;
  String h = u.substring(7); int e = h.indexOf('/'); if (e >= 0) h = h.substring(0, e); e = h.indexOf(':'); if (e >= 0) h = h.substring(0, e);
  if (h.endsWith(".local") || (h.length() && h.indexOf('.') < 0)) return true;
  IPAddress ip; if (!ip.fromString(h)) return false;
  return ip[0] == 10 || (ip[0] == 192 && ip[1] == 168) || (ip[0] == 172 && ip[1] >= 16 && ip[1] <= 31);
}
unsigned long epochNow(bool &fix);                     // the clock, defined after syncPrices
bool haveNet() { return wifiSsid.length() && serverAllowed(serverUrl) && devToken.length() > 20; }

// All requests go through one task on core 0 and one connection that stays open: a TLS handshake costs the ESP32 more than a second,
// a request on an open connection only the round trip. The caller still gets a simple "send and get the answer" function, but while it
// waits the scale keeps weighing, keeps the camera link alive and keeps the screen up to date.
bool receiveUpdate();                                 // defined below: the answer of this request is the new firmware
struct NetJob { bool update = false; const char* method; String url; const uint8_t* data; size_t len; const char* type; uint32_t timeout; int code; String out; } job;
TaskHandle_t netTaskH = nullptr; SemaphoreHandle_t netDone = nullptr;
// The library checks who signed the server's certificate and that the name matches, but not the dates. This does it for every new connection,
// before the token is sent. The time comes from the internet (NTP). Until that has arrived, the last time this scale knew has to do:
// it still exposes a certificate that has run out before then.
uint64_t dateNumber(int y, int mo, int d, int h, int mi, int s) { return ((((y * 100ULL + mo) * 100 + d) * 100 + h) * 100 + mi) * 100 + s; }
bool certDatesOk(const mbedtls_x509_crt* c) {
  time_t t = time(nullptr); bool exact = t > 1700000000; bool fix; if (!exact) t = (time_t)epochNow(fix);
  struct tm n; gmtime_r(&t, &n); uint64_t now = dateNumber(n.tm_year + 1900, n.tm_mon + 1, n.tm_mday, n.tm_hour, n.tm_min, n.tm_sec);
  if (!c) return false;
  const mbedtls_x509_time &a = c->valid_from, &b = c->valid_to;
  if (now > dateNumber(b.year, b.mon, b.day, b.hour, b.min, b.sec)) { flog('E', "scale", "The server's certificate has expired: not connecting"); return false; }
  if (exact && now < dateNumber(a.year, a.mon, a.day, a.hour, a.min, a.sec)) { flog('E', "scale", "The server's certificate is not valid yet: not connecting"); return false; }
  return true;
}
struct CheckedClient : NetworkClientSecure {
  using NetworkClientSecure::connect;
  int connect(const char* host, uint16_t port, int32_t timeout) override {
    if (!NetworkClientSecure::connect(host, port, timeout)) return 0;
    if (certDatesOk(getPeerCertificate())) return 1;
    stop(); return 0;
  }
};
CheckedClient tlsClient; WiFiClient tcpClient; HTTPClient http;
void netTask(void*) {
  for (;;) {
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    bool tls = job.url.startsWith("https://"); job.code = -1; job.out = "";
    http.setReuse(true); http.setTimeout(job.timeout); http.setConnectTimeout(tls ? 5000 : 1500);
    if (tls ? http.begin(tlsClient, job.url) : http.begin(tcpClient, job.url)) {
      http.addHeader("Authorization", "Bearer " + devToken);
      if (job.type) http.addHeader("Content-Type", job.type);
      job.code = http.sendRequest(job.method, (uint8_t*)job.data, job.len);
      if (job.update) { if (job.code == 200) job.code = receiveUpdate() ? 200 : -2; else snprintf(updWhy, sizeof(updWhy), "The server did not send the file (%d)", job.code); }
      else if (job.code > 0) job.out = http.getString();
      http.end();
    }
    if (job.code <= 0) { tlsClient.stop(); tcpClient.stop(); }          // a dead connection must not be used again
    xSemaphoreGive(netDone);
  }
}
struct UpdOrder { long id = 0; String kind, sha, ticket; long size = 0; unsigned long at = 0, sent = 0; int tries = 0; } upd;
// Writes the new firmware next to the running one. It is used only if every byte is right; the old one stays until the new one has reached the server.
bool receiveUpdate() {
  static uint8_t part[2048]; long done = 0; unsigned long last = millis(); mbedtls_sha256_context sum;
  if (http.getSize() != upd.size || !Update.begin(upd.size)) { snprintf(updWhy, sizeof(updWhy), "The file does not fit on the scale board"); return false; }
  mbedtls_sha256_init(&sum); mbedtls_sha256_starts(&sum, 0);
  NetworkClient* in = http.getStreamPtr(); bool ok = true;
  while (done < upd.size && ok) {
    int n = in->available();
    if (n <= 0) { if (millis() - last > 15000 || !in->connected()) break; delay(2); continue; }
    n = in->read(part, min((long)min(n, (int)sizeof(part)), upd.size - done)); if (n <= 0) continue;
    mbedtls_sha256_update(&sum, part, n); ok = Update.write(part, n) == (size_t)n;
    done += n; last = millis(); updPct = done * 100 / upd.size;
  }
  uint8_t d[32]; char hex[65]; mbedtls_sha256_finish(&sum, d); mbedtls_sha256_free(&sum);
  for (int i = 0; i < 32; i++) snprintf(hex + 2 * i, 3, "%02x", d[i]);
  if (!ok) snprintf(updWhy, sizeof(updWhy), "Writing to the scale board failed");
  else if (done < upd.size) snprintf(updWhy, sizeof(updWhy), "The download stopped half-way");
  else if (upd.sha != hex) snprintf(updWhy, sizeof(updWhy), "The file arrived damaged");
  else if (!Update.end(true)) snprintf(updWhy, sizeof(updWhy), "This is not a firmware for the scale board");
  else return true;
  Update.abort(); return false;
}
void netStart() {
  tlsClient.useBuiltinCACertBundle(); tlsClient.setHandshakeTimeout(8);
  netDone = xSemaphoreCreateBinary(); xTaskCreatePinnedToCore(netTask, "net", 12288, nullptr, 1, &netTaskH, 0);
}
void netClose() { http.end(); tlsClient.stop(); tcpClient.stop(); }     // frees about 45 KB (only called while the task is idle)
int request(const char* method, const String& path, const uint8_t* data, size_t len, const char* type, String &out, int tries, uint32_t timeout) {
  int code = -1;
  for (int a = 0; a < tries; a++) {
    if (WiFi.status() != WL_CONNECTED || !haveNet()) return -1;
    job.update = false; job.method = method; job.url = serverUrl + path; job.data = data; job.len = len; job.type = type; job.timeout = timeout;
    xTaskNotifyGive(netTaskH);
    while (xSemaphoreTake(netDone, pdMS_TO_TICKS(5)) != pdTRUE) { esp_task_wdt_reset(); sampleWeight(); superviseLink(); ui(); }
    code = job.code; srvLastCode = code;
    if (code > 0) { out = job.out; job.out = ""; break; }
    delay(200);
  }
  return code;
}
// tries > 1 is used for messages that must not be lost (results, reports, pictures)
int httpCall(const char* method, const String& path, const String* body, String &out, int tries = 1) {
  return request(method, path, body ? (const uint8_t*)body->c_str() : nullptr, body ? body->length() : 0, body ? "application/json" : nullptr, out, tries, 5000);
}
int httpPostBin(const String& path, uint8_t* data, size_t len, String &out) { return request("POST", path, data, len, "image/jpeg", out, 3, 12000); }
bool srvWarned = false; int srvFails = 0;     // consecutive failed calls to the app: after 2 the scale stops probing while an item is on it (stand-alone use, e.g. on a power bank)
void noteSrv(bool ok) {
  if (ok) { if (srvWarned) flog('I', "scale", "Reached the app again"); else if (!srvSeen) flog('I', "scale", "Connected to the app"); srvWarned = false; srvOk = true; srvSeen = true; srvFailUntil = 0; srvFails = 0; }
  else { if (!srvWarned && WiFi.status() == WL_CONNECTED) { srvWarned = true; flog('W', "scale", "Cannot reach the server (code %d): check the internet connection and the server address", srvLastCode); } srvOk = false; if (srvFails < 100) srvFails++; srvFailUntil = millis() + (srvFails < 3 ? 2500UL : 8000UL); }
}
// The new firmware is kept only after it has reached the server. Until then a restart, or five minutes without a connection, brings the old one back.
extern "C" bool verifyRollbackLater() { return true; }
void confirmFirmware() {
  static bool done = false; if (done) return;
  if (srvOk) { done = true; esp_ota_mark_app_valid_cancel_rollback(); return; }
  esp_ota_img_states_t st;
  if (millis() > 300000UL) { done = true; if (esp_ota_get_state_partition(esp_ota_get_running_partition(), &st) == ESP_OK && st == ESP_OTA_IMG_PENDING_VERIFY) esp_ota_mark_app_invalid_rollback_and_reboot(); }
}
// ---------- commands from the app (arrive in the telemetry reply, results go back by POST) ----------
struct CRes { bool have = false; long id = 0; bool ok = false; char data[290]; char err[130]; } cres;
long lastCmdId = 0; unsigned long rebootAt = 0;
void cmdDone(long id, bool ok, const char* data, const char* err) {
  if (!id) return;
  cres.have = true; cres.id = id; cres.ok = ok; strncpy(cres.data, (data && *data) ? data : "{}", 289); cres.data[289] = 0; strncpy(cres.err, err ? err : "", 129); cres.err[129] = 0;
  for (char* p = cres.err; *p; p++) if (*p == '"' || *p == '\\') *p = ' ';
  if (!ok) flog('W', "scale", "Command failed: %s", cres.err);
}
void flushCmdResult() {
  if (!cres.have || !srvOk || millis() < srvFailUntil) return;
  String body = String("{\"id\":") + cres.id + ",\"ok\":" + (cres.ok ? "true" : "false") + ",\"data\":" + cres.data + ",\"error\":\"" + cres.err + "\"}";
  String out; int code = httpCall("POST", "/api/device/scale/cmd-result", &body, out, 3);
  if (code >= 200 && code < 300) cres.have = false; else if (code == 422) { cres.have = false; flog('W', "scale", "The app rejected a command result"); }
}
void tftColors() { uint16_t c[5] = {ST77XX_RED, ST77XX_GREEN, ST77XX_BLUE, ST77XX_YELLOW, ST77XX_WHITE}; for (int i = 0; i < 5; i++) { tft.fillScreen(c[i]); delay(260); } tft.fillScreen(ST77XX_BLACK); tft.setTextSize(2); tft.setTextColor(ST77XX_WHITE); tft.setCursor(8, 50); tft.print("Screen OK"); }
bool P() { return tft.width() < tft.height(); }            // portrait (128 x 160) or landscape (160 x 128)?
void tftNamesSplash() {                                     // the MassVision start-up logo (lime screen, black mark, name, ruler)
  if (P()) tft.drawRGBBitmap(0, 0, SPLASH_IMG, SPLASH_W, SPLASH_H);
  else { tft.fillScreen(tft.color565(216, 237, 40)); tft.setTextSize(3); tft.setTextColor(ST77XX_BLACK, tft.color565(216, 237, 40)); tft.setCursor(8, 50); tft.print("MassVision"); }
}
void drawRotTest(int r);
unsigned long tftHold = 0; int lastMode = -1;
int demoStep = -1; unsigned long demoAt = 0;                 // screen demo: cycles through every screen with sample data
void sdTest(long id, int kb) {
  if (!SD.begin(SD_CS, SPI, 4000000)) { digitalWrite(SD_CS, HIGH); cmdDone(id, false, "", "Could not read the SD card: check the card and its wiring"); return; }
  uint8_t t = SD.cardType(); const char* ty = t == CARD_MMC ? "MMC" : t == CARD_SD ? "SD" : t == CARD_SDHC ? "SDHC/SDXC" : "unknown";
  unsigned long cardMB = (unsigned long)(SD.cardSize() / (1024ULL * 1024ULL)), totMB = (unsigned long)(SD.totalBytes() / (1024ULL * 1024ULL));
  uint8_t* buf = (uint8_t*)malloc(512); if (!buf) { SD.end(); cmdDone(id, false, "", "Not enough memory for the SD test"); return; }
  for (int i = 0; i < 512; i++) buf[i] = (uint8_t)(i * 7 + 13);
  int blocks = kb * 2; bool good = true; unsigned long wms = 1, rms = 1;
  File f = SD.open("/_test.bin", FILE_WRITE);
  if (!f) { free(buf); SD.end(); cmdDone(id, false, "", "The SD card is readable but writing failed (card locked or full?)"); return; }
  unsigned long t0 = millis(); for (int b = 0; b < blocks && good; b++) good = f.write(buf, 512) == 512; f.close(); wms = max(1UL, millis() - t0);
  f = SD.open("/_test.bin", FILE_READ);
  if (f) { uint8_t rb[512]; t0 = millis(); for (int b = 0; b < blocks && good; b++) { good = f.read(rb, 512) == 512 && !memcmp(rb, buf, 512); } f.close(); rms = max(1UL, millis() - t0); } else good = false;
  SD.remove("/_test.bin"); SD.end(); digitalWrite(SD_CS, HIGH); free(buf);
  char o[250]; snprintf(o, sizeof(o), "{\"verify\":%s,\"type\":\"%s\",\"cardMB\":%lu,\"totalMB\":%lu,\"kb\":%d,\"writeKBs\":%lu,\"readKBs\":%lu}", good ? "true" : "false", ty, cardMB, totMB, kb, kb * 1000UL / wms, kb * 1000UL / rms);
  flog(good ? 'I' : 'E', "scale", "SD test %s (%s, %d KB)", good ? "passed" : "FAILED", ty, kb);
  cmdDone(id, true, o, "");
}
struct Deferred { bool have = false; long id = 0; int mode = 0; unsigned long since = 0; } deferred;   // mode: 0 normal, 1 picture only
void startTestSnap(long id, int mode) {
  testCmdId = id; testRaw = mode == 1; snapQ = mode; snapSession = "test"; snapTries = 0; nextSnapAt = 0; startSnap();
}
void deferLoop() {
  if (!deferred.have) return;
  if (!linkUp) { cmdDone(deferred.id, false, "", "The camera board is not reachable (wireless link down)"); deferred.have = false; return; }
  if (!(snapBusy || resultPending || shotP.have || imgState != IMG_IDLE || testCmdId)) { deferred.have = false; startTestSnap(deferred.id, deferred.mode); return; }
  if (millis() - deferred.since > 30000) { cmdDone(deferred.id, false, "", "The camera stayed busy for 30 s; try again"); deferred.have = false; }
}
// "update" with kind:size:sha256:ticket. kind = scale (this board), camera (its firmware) or model (what the camera recognises)
void updateDone(bool ok, const char* why) { cmdDone(upd.id, ok, "{}", why); updStep = 0; upd.id = 0; upd.ticket = ""; }
void startUpdate(long id, const String& arg) {
  int a = arg.indexOf(':'), b = arg.indexOf(':', a + 1), c = arg.indexOf(':', b + 1);
  if (a < 0 || b < 0 || c < 0) { cmdDone(id, false, "", "The update order is not valid"); return; }
  if (updStep) { cmdDone(id, false, "", "Another update is still running"); return; }
  if (present) { cmdDone(id, false, "", "Take the item off the scale first"); return; }
  upd.id = id; upd.kind = arg.substring(0, a); upd.size = arg.substring(a + 1, b).toInt(); upd.sha = arg.substring(b + 1, c); upd.ticket = arg.substring(c + 1); upd.at = millis(); upd.sent = 0; upd.tries = 0;
  updEvent = 0; updPct = 0; updWhy[0] = 0;
  if (upd.kind == "scale") {
    updStep = 9; netClose();
    job.update = true; job.method = "GET"; job.url = serverUrl + "/api/device/update/" + upd.ticket; job.data = nullptr; job.len = 0; job.type = nullptr; job.timeout = 15000;
    xTaskNotifyGive(netTaskH);
    while (xSemaphoreTake(netDone, pdMS_TO_TICKS(5)) != pdTRUE) { esp_task_wdt_reset(); sampleWeight(); superviseLink(); ui(); }
    const bool ok = job.code == 200; netClose(); job.update = false;
    if (!ok && !updWhy[0]) snprintf(updWhy, sizeof(updWhy), "The server could not be reached");
    updateDone(ok, updWhy);
    if (ok) { flog('I', "scale", "New firmware stored, starting it"); rebootAt = millis() + 1500; }
    return;
  }
  if (!secure.on()) { updateDone(false, "Link the two boards first (Developer, Install): the Wi-Fi password is only passed on over an encrypted link"); return; }
  updStep = 1;
}
void updateLoop() {                                       // the camera board: pass the order on, follow the progress, wait until it is back
  if (updStep < 1 || updStep > 3) return;
  const unsigned long now = millis();
  if (updStep == 1) {
    if (updEvent) { updStep = 2; upd.at = now; return; }
    if (linkUp && camInfoOk() && now - upd.sent > 2000) {
      if (upd.tries++ >= 12) { updateDone(false, "The camera board did not take the update. Restart it and try again"); return; }
      upd.sent = now; char m[SecureLink::kMaxText];
      int n = snprintf(m, sizeof(m), "UN:%s\n%s", wifiSsid.c_str(), wifiPass.c_str()); linkSend(m, n); delay(8);
      n = snprintf(m, sizeof(m), "UF:%s:%ld:%s", upd.kind.c_str(), upd.size, upd.sha.c_str()); linkSend(m, n); delay(8);
      n = snprintf(m, sizeof(m), "UG:%s:%s", upd.ticket.c_str(), serverUrl.c_str()); linkSend(m, n);
      memset(m, 0, sizeof(m));
    }
    if (now - upd.at > 45000) updateDone(false, camInfoOk() ? "The camera board does not answer" : "The camera board needs its firmware once with the cable (Developer, Install)");
  } else if (updStep == 2) {
    if (updEvent == 3) { updateDone(false, updWhy); return; }
    if (updEvent == 2) { updStep = 3; upd.at = now; camNames = 0; camNamesHave = 0; camModel[0] = 0; camInfoAsk = false; return; }
    if (now - upd.at > 240000) updateDone(false, "The camera board did not finish the update");
  } else {
    if (now - upd.at > 5000 && !camInfoAsk && !camInfoOk()) { camInfoAsk = true; camInfoTries = 0; }
    if (camInfoOk()) { flog('I', "scale", "The camera board is updated"); updateDone(true, ""); }
    else if (now - upd.at > 90000) updateDone(false, "The camera board did not come back. Switch the scale off and on");
  }
}
void execCmd(long id, String op, String arg) {
  lastCmdId = id; char o[200];
  flog('I', "scale", "App asked: %s %s", op.c_str(), op == "update" ? arg.substring(0, arg.indexOf(':')).c_str() : arg.c_str());
  if (op == "tare") { if (doTare()) { snprintf(o, sizeof(o), "{\"offset\":%ld}", offsetRaw); cmdDone(id, true, o, ""); } else cmdDone(id, false, "", lastErr.c_str()); }
  else if (op == "cal") { if (doCal(arg.toFloat())) { snprintf(o, sizeof(o), "{\"factor\":%.4f}", factor); cmdDone(id, true, o, ""); } else cmdDone(id, false, "", lastErr.c_str()); }
  else if (op == "setcal") { float f = arg.toFloat(); if (f == 0) { cmdDone(id, false, "", "Invalid calibration factor"); return; } factor = f; calibrated = true; prefs.putFloat("fac", f); prefs.putBool("cal", true); resetWindows(); flog('I', "scale", "Calibration set (factor %.2f)", f); snprintf(o, sizeof(o), "{\"factor\":%.4f}", f); cmdDone(id, true, o, ""); }
  else if (op == "calreset") { factor = 1; calibrated = false; prefs.putFloat("fac", 1.0f); prefs.putBool("cal", false); resetWindows(); flog('W', "scale", "Calibration cleared"); cmdDone(id, true, "{}", ""); }
  else if (op == "thr") { float v = arg.toFloat(); if (v <= 0) { cmdDone(id, false, "", "Invalid threshold"); return; } thrCounts = max(1L, (long)(v * (calibrated ? fabsf(factor) : 1.0f))); prefs.putLong("thr", thrCounts); snprintf(o, sizeof(o), "{\"thr\":%ld}", thrCounts); cmdDone(id, true, o, ""); }
  else if (op == "avg" || op == "noise") {
    if (meas.on) { cmdDone(id, false, "", "Another measurement is still running"); return; }
    int secs = arg.toInt(); if (op == "avg") secs = constrain(secs ? secs : 3, 1, 10); else secs = constrain(secs ? secs : 20, 5, 30);
    meas.on = true; meas.kind = op == "avg" ? 1 : 2; meas.t0 = millis(); meas.dur = secs * 1000UL; meas.n = 0; meas.cmdId = id;
  }
  else if (op == "snap") {
    if (!linkUp) { cmdDone(id, false, "", "The camera board is not reachable (wireless link down). Check it has power."); return; }
    if (snapBusy || resultPending || shotP.have || imgState != IMG_IDLE || testCmdId) {            // finish the current picture first, then take this one
      if (deferred.have) { cmdDone(id, false, "", "Another picture request is already waiting"); return; }
      deferred.have = true; deferred.id = id; deferred.mode = arg == "raw" ? 1 : 0; deferred.since = millis(); flog('I', "scale", "Camera busy: this picture will be taken right after the current one"); return;
    }
    startTestSnap(id, arg == "raw" ? 1 : 0);
  }
  else if (op == "warm") { if (!linkUp) { cmdDone(id, false, "", "The camera board is not reachable"); return; } nowSend("WARM:1"); cmdDone(id, true, "{\"ok\":true}", ""); }    // teaching mode: keep the camera awake between photos
  else if (op == "health") { if (!linkUp) { cmdDone(id, true, "{\"ok\":false}", ""); return; } healthCmdId = id; healthAt = 0; }
  else if (op == "inet") {
    if (WiFi.status() != WL_CONNECTED) { cmdDone(id, true, "{\"ok\":false}", ""); return; }
    WiFiClient tcp; HTTPClient c; c.setTimeout(3500); c.setConnectTimeout(2500); unsigned long t0 = millis(); int code = -1;
    if (c.begin(tcp, "http://connectivitycheck.gstatic.com/generate_204")) { code = c.GET(); c.end(); }
    snprintf(o, sizeof(o), "{\"ok\":%s,\"code\":%d,\"ms\":%lu}", code == 204 ? "true" : "false", code, millis() - t0); cmdDone(id, true, o, "");
  }
  else if (op == "sd") sdTest(id, constrain(arg.toInt() ? arg.toInt() : 128, 16, 1024));
  else if (op == "tft" && arg.startsWith("rot")) {
    int r = arg.substring(3).toInt() & 3; tft.setRotation(r); prefs.putUChar("rot", (uint8_t)r); drawRotTest(r); tftHold = millis() + 9000;
    flog('I', "scale", "Screen direction set to %d (%s) and saved", r, (r % 2 == 0) ? "portrait" : "landscape"); cmdDone(id, true, "{}", "");
  }
  else if (op == "tft" && arg.startsWith("inv")) { int v = arg.substring(3).toInt() ? 1 : 0; tft.invertDisplay(v); prefs.putUChar("inv", (uint8_t)v); lastMode = -1; flog('I', "scale", "Screen colour inversion %s and saved", v ? "ON" : "OFF"); cmdDone(id, true, "{}", ""); }
  else if (op == "tft" && arg == "demo") { demoStep = 0; demoAt = 0; flog('I', "scale", "Screen demo started"); cmdDone(id, true, "{}", ""); }
  else if (op == "tft") { if (arg == "colors") tftColors(); else if (arg == "names") tftNamesSplash(); else tft.fillScreen(ST77XX_BLACK); tftHold = millis() + 5000; cmdDone(id, true, "{}", ""); }
  else if (op == "reboot") { cmdDone(id, true, "{}", ""); rebootAt = millis() + 1200; }
  else if (op == "update") startUpdate(id, arg);
  else if (op == "scan") {                                                    // nearby 2.4 GHz networks as the scale sees them (the chip has no 5 GHz)
    int n = WiFi.scanNetworks(false, false, false, 160), cnt = n > 48 ? 48 : n;   // short dwell per channel: the camera link must not time out during the scan
    bool used[48] = {false};
    JsonDocument d; JsonArray list = d["nets"].to<JsonArray>();
    while (list.size() < 12) {                                                 // strongest first, one entry per name
      int bi = -1, br = -1000;
      for (int i = 0; i < cnt; i++) if (!used[i] && WiFi.RSSI(i) > br) { br = WiFi.RSSI(i); bi = i; }
      if (bi < 0) break;
      used[bi] = true; String name = WiFi.SSID(bi); if (!name.length()) continue;
      bool dup = false; for (JsonObject e : list) if (e["s"].as<String>() == name) dup = true;
      if (dup) continue;
      JsonObject e = list.add<JsonObject>(); e["s"] = name; e["r"] = br; e["e"] = (WiFi.encryptionType(bi) != WIFI_AUTH_OPEN);
    }
    WiFi.scanDelete(); String res; serializeJson(d, res); cmdDone(id, true, res.c_str(), "");
  }
  else if (op == "usenet") {
    int j = -1; for (int i = 0; i < nNets; i++) if (nets[i].ssid == arg) j = i;
    if (j < 0) { cmdDone(id, false, "", "That network is not saved on the scale"); return; }
    if (WiFi.status() == WL_CONNECTED && WiFi.SSID() == arg) { cmdDone(id, true, "{\"already\":true}", ""); return; }
    cmdDone(id, true, "{}", ""); preferNet = j; avoidNet = -1; switchAt = millis() + 900;       // the answer goes out first, then the scale hops
    flog('I', "scale", "Switching to the saved network '%s'", arg.c_str());
  }
  else cmdDone(id, false, "", "Unknown command");
}
const char* stateName() {
  if (!calibrated) return "UNCALIBRATED"; if (!present) return "EMPTY"; if (!stableHeld) return "SETTLING";
  if (snapTries >= maxTries() && !snapBusy && !resultPending) return "RETRY";
  if ((srvOk && srvProduct.length() && srvProduct != "?" && srvName.length()) || (!srvOk && locHave)) return "IDENTIFIED";
  return "IDENTIFYING";
}
unsigned long lastProd = 0;                                       // when the offline price list was fetched
unsigned long pace = 500; long sentG = -1; int sentState = -1;     // pace: how soon the next report is due when nothing changes (set by the server)
int reportState() { return (present ? 1 : 0) | (stableHeld ? 2 : 0) | (linkUp ? 4 : 0) | (calibrated ? 8 : 0); }
void applyDisplay(JsonVariant v) {                         // what the server says is on the scale: name, price and total for the screen
  if (v.isNull()) return;
  srvSession = String((const char*)(v["session"] | "")); srvProduct = String((const char*)(v["product_id"] | ""));
  srvName = String((const char*)(v["name"] | "")); srvPrice = String((const char*)(v["price_kg"] | "")); srvTotal = String((const char*)(v["total"] | ""));
  srvSource = String((const char*)(v["source"] | "")); srvWeightG = v["weight_g"] | 0; srvConf = v["confidence"] | 0.0f;
}
void postWeight() {
  long gn = (calibrated && present) ? lroundf(shownG()) : 0;
  bool changed = reportState() != sentState || labs(gn - sentG) >= 2;
  if (millis() - lastPost < (changed ? 400UL : pace) || millis() < srvFailUntil) return;
  if (!srvOk && srvFails >= 2 && present) return;          // no connection and something is being weighed: leave the scale alone
  lastPost = millis(); sentG = gn; sentState = reportState();
  long g = (calibrated && present) ? max(0L, lroundf(shownG())) : 0;
  JsonDocument d; d["grams"] = g; d["stable"] = (calibrated && present && stableHeld && g >= 5); d["cal"] = calibrated;
  d["link"] = linkUp; d["sec"] = secure.on(); d["ch"] = WiFi.channel(); d["rssi"] = WiFi.RSSI(); d["bot_temp"] = temperatureRead();
  d["raw"] = lastRaw; d["delta"] = lastAvg - offsetRaw; d["range8"] = range8; d["thr"] = thrCounts; d["stab"] = stabCounts; d["present"] = present;
  d["state"] = stateName(); d["up"] = (long)(millis() / 1000); d["heap"] = (int)(ESP.getFreeHeap() / 1024); d["fw"] = FW_NAME; d["ip"] = WiFi.localIP().toString();
  d["tries"] = snapTries; d["factor"] = factor; d["ssid"] = wifiSsid; d["locked"] = locked;
  { JsonArray na = d["nets"].to<JsonArray>(); for (int i = 0; i < nNets; i++) na.add(nets[i].ssid); }
  if (camHealthOk) { d["cam_temp"] = camTempX10 / 10.0; JsonObject c = d["cam"].to<JsonObject>(); c["up"] = camUp; c["heap"] = camHeap; c["psram"] = camPsram; c["cpu"] = camCpu; c["ch"] = camCh; }
  if (linkUp && camInfoOk()) { d["cam_fw"] = camFw; char m[17]; memcpy(m, camModel, 16); m[16] = 0; d["cam_model"] = m; }
  static char lq[6][LOGW]; int nl = logPeek(lq, 6);
  if (nl) { JsonArray la = d["log"].to<JsonArray>(); for (int i = 0; i < nl; i++) la.add((const char*)lq[i]); }
  String body; serializeJson(d, body); String out;
  int code = httpCall("POST", "/api/device/scale", &body, out);
  noteSrv(code >= 200 && code < 300);
  if (!srvOk) return;
  logAdvance(nl);
  JsonDocument r; if (deserializeJson(r, out)) return;
  applyDisplay(r["display"]); pace = constrain((long)(r["next_ms"] | 1000L), 300L, 30000L);
  JsonArray ra = r["cfg"]["roi"].as<JsonArray>();
  if (!ra.isNull() && ra.size() == 3) {
    int a = ra[0] | 320, bb = ra[1] | 240, c2 = ra[2] | 480;
    if (a != roiCx || bb != roiCy || c2 != roiSz) { roiCx = a; roiCy = bb; roiSz = c2; roiAcked = false; cfgp.putString("roi", String(a) + "," + bb + "," + c2); flog('I', "scale", "Picture area %d,%d size %d (sending to the camera)", a, bb, c2); }
  }
  { double nw = r["cfg"]["now"] | 0.0; if (nw > 1.7e9) noteTime((unsigned long)nw); }
  { const uint32_t mark = r["cfg"]["prices"] | 0UL; static uint32_t have = 0; if (mark && mark != have) { have = mark; lastProd = 0; } }        // a price changed: fetch the offline list now
  if (!r["cfg"]["auto"].isNull()) autoOn = r["cfg"]["auto"] | true;
  { String wm = String((const char*)(r["cfg"]["weigh"] | "fast")); bool wf = wm != "accurate"; if (wf != weighFast) { weighFast = wf; prefs.putBool("wfast", wf); flog('I', "scale", "Weighing mode: %s", wf ? "fast" : "careful"); } }
  JsonObject cm = r["cmd"].as<JsonObject>();
  if (!cm.isNull()) { long id = cm["id"] | 0L; if (id && id != lastCmdId) execCmd(id, String((const char*)(cm["op"] | "")), String((const char*)(cm["arg"] | ""))); }
}
bool diagReady(int forSnap) { return (diag.have && diag.id == forSnap) || millis() > diagDeadline; }
void addDiagJson(JsonDocument& d, int forSnap) {
  d["snap_id"] = forSnap;
  if (diag.have && diag.id == forSnap) {
    d["mean"] = diag.mean; d["std"] = diag.std; d["sharp"] = diag.sharp; d["cam_ms"] = diag.camMs; d["infer_ms"] = diag.inferMs; d["jpeg_len"] = diag.jpgLen;
    JsonArray top = d["top"].to<JsonArray>();
    for (int k = 0; k < 3; k++) if (diag.idx[k] >= 0) { JsonObject t = top.add<JsonObject>(); t["label"] = labelOf(diag.idx[k]); t["conf"] = diag.conf[k] / 1000.0; }
  }
}
String imgPath;
void requestImage(int forSnap, const String& diagId) {                 // failed shot / test photo: the picture goes to the diagnostics
  imgId = forSnap; imgDiagId = diagId; imgPath = "/api/device/scale/snapshot?diag=" + diagId; imgNone = false; imgState = IMG_REQ; imgTx = 0;
}
// the server's answer to a camera result
void onRecognitionReply(int code, const String& out, int snap) {
  noteSrv(code > 0 && code < 500 && code != 401 && code != 403);        // 409 means the app is reachable but ignored a stale result
  Serial.printf("{\"ev\":\"result\",\"http\":%d,\"body\":%s}\n", code, out.length() ? out.c_str() : "null");
  if (code >= 200 && code < 300) {
    JsonDocument r;
    if (!deserializeJson(r, out)) {
      if (r["accepted"] | false) { applyDisplay(r["display"]); failShort = ""; flog('I', "scale", "PERF sale: accepted %lu ms after the item was placed (attempt %d)", millis() - presentSince, snapTries); }
      else if (!r["reason"].isNull()) {
        flog('W', "scale", "Not accepted: %s", (const char*)(r["reason"] | ""));
      }
      // the app asks for the picture when it must keep it: a failed shot, or any item while "Collect photos while selling" is on
      if ((r["want_image"] | false) && r["diag_id"].is<const char*>() && imgState == IMG_IDLE) requestImage(snap, String((const char*)r["diag_id"]));
    }
  }
  else if (code == 409) { nextSnapAt = millis() + 4000; }                // item moved or session changed: wait, do not hammer the camera
}
void imgFree() { imgState = IMG_IDLE; delay(5); if (imgBuf) { free(imgBuf); imgBuf = nullptr; } }
void imgFinish(bool ok, const char* why) {
  imgFree();
  if (ok) flog('I', "scale", "Picture from the camera sent to the app"); else flog('W', "scale", "No picture for the app: %s", why);
  if (testCmdId) { char o[80]; snprintf(o, sizeof(o), "{\"diag_id\":\"%s\"}", testDiagId.c_str()); cmdDone(testCmdId, true, o, ""); testCmdId = 0; testDiagId = ""; snapTries = 0; }
}
void imgLoop() {
  unsigned long now = millis();
  if (imgState == IMG_REQ) {
    if (ESP.getMaxAllocHeap() < IMG_CAP + 6000) netClose();            // make room: the connection opens again for the upload
    if (ESP.getMaxAllocHeap() < IMG_CAP + 6000) { imgFinish(false, "not enough free memory"); return; }
    imgBuf = (uint8_t*)malloc(IMG_CAP); if (!imgBuf) { imgFinish(false, "not enough free memory"); return; }
    imgGot = 0; imgN = 0; imgLen = 0; imgNone = false; imgState = IMG_HDR; imgLastTx = now; imgTx = 1; imgT0 = now; nowSend("IMG?:%d", (int)imgId);
  } else if (imgState == IMG_HDR) {
    if (imgNone) imgFinish(false, "the camera has no picture for this shot (it failed before taking one, or it was too big)");
    else if (now - imgLastTx > 700) { if (imgTx >= 5) imgFinish(false, "the camera did not send the picture"); else { nowSend("IMG?:%d", (int)imgId); imgLastTx = now; imgTx++; } }
  } else if (imgState == IMG_RECV) {
    if (imgGot >= imgN) {
      imgState = IMG_UPLOAD;
      bool good = imgLen > 500 && imgBuf[0] == 0xFF && imgBuf[1] == 0xD8 && imgBuf[imgLen - 2] == 0xFF && imgBuf[imgLen - 1] == 0xD9;
      if (!good) { imgFinish(false, "the picture arrived damaged"); return; }
      unsigned long tUp0 = millis(), tRecv = tUp0 - imgT0;
      String out; int code = httpPostBin(imgPath, imgBuf, imgLen, out);
      flog(code >= 200 && code < 300 ? 'I' : 'W', "scale", "PERF image snap=%d %d KB: camera to scale %lu ms, scale to app %lu ms, app answered %d", (int)imgId, imgLen / 1024, tRecv, millis() - tUp0, code);
            imgFinish(code >= 200 && code < 300, "the app did not accept the picture");
    } else if (now - imgLastRx > 6000) { char w[60]; snprintf(w, sizeof(w), "picture incomplete (%d of %d parts)", (int)imgGot, (int)imgN); imgState = IMG_IDLE; delay(5); imgFinish(false, w); }
  }
}
// failed attempt or test photo: tell the app what happened (with the picture statistics)
void sendShot() {
  if (!shotP.have || !diagReady(shotP.snapId)) return;
  if (WiFi.status() == WL_CONNECTED && !srvOk && millis() - shotP.since < 9000) return;   // app unreachable for a moment: wait for it
  shotP.have = false;
  if (WiFi.status() != WL_CONNECTED || !srvOk) { if (testCmdId) { cmdDone(testCmdId, false, "", "The scale cannot reach the app"); testCmdId = 0; } return; }
  JsonDocument d; d["kind"] = shotP.kind; d["session"] = shotP.session; d["ok"] = shotP.ok;
  if (!shotP.ok) d["err"] = shotP.err;
  else if (!testRaw) { d["label"] = labelOf(shotP.idx); d["confidence"] = shotP.conf / 1000.0; d["margin"] = shotP.margin / 1000.0; }
  addDiagJson(d, shotP.snapId);
  String body; serializeJson(d, body); String out; unsigned long tPost = millis(); int code = httpCall("POST", "/api/device/scale/shot", &body, out, 3);
  flog('I', "scale", "PERF post snap=%d shot=%lu ms http=%d", shotP.snapId, millis() - tPost, code);
  noteSrv(code >= 200 && code < 300);
  JsonDocument r; bool parsed = code >= 200 && code < 300 && !deserializeJson(r, out);
  if (!parsed) { if (testCmdId) { cmdDone(testCmdId, false, "", "The app did not accept the shot report"); testCmdId = 0; } return; }
  String did = String((const char*)(r["diag_id"] | "")); bool want = r["want_image"] | false;
  if (testCmdId) testDiagId = did;
  if (want && did.length()) requestImage(shotP.snapId, did);
  else if (testCmdId) { char o[80]; snprintf(o, sizeof(o), "{\"diag_id\":\"%s\"}", did.c_str()); cmdDone(testCmdId, true, o, ""); testCmdId = 0; testDiagId = ""; snapTries = 0; }
}
void recordSale(const char* pid, long g, const String& price, const String& total, float conf);   // stand-alone memory (defined after syncPrices)
void evLog(const char* what, const char* label, int conf, int margin, long g);
void sendResult() {
  if (!resultPending || !diagReady(pendSnap)) return;
  if (pendSession == "early") {                              // taken before the weight was locked: attach it to the sale as soon as there is one
    if (!present) { resultPending = false; snapSession = ""; snapTries = 0; return; }              // item taken away again
    if (!(srvOk && stableHeld && srvSession.length() && !srvProduct.length())) { if (millis() - pendSince > 9000) { resultPending = false; snapSession = ""; snapTries = 0; nextSnapAt = millis() + 3000; } return; }
    pendSession = srvSession; snapSession = srvSession;
  }
  if (WiFi.status() == WL_CONNECTED && !srvOk && srvSeen && millis() - pendSince < 7000) return;   // app unreachable for a moment: wait
  if (WiFi.status() != WL_CONNECTED || !srvOk) {          // stand-alone: decide here with the synced price list
    resultPending = false;
    const char* lb = labelOf(pendIdx);
    String pr = priceFor(lb);
    if (pendConf >= 700 && pendMargin >= 100 && pr.length() && present) {
      locG = max(0L, lroundf(shownG())); locName = lb; locPrice = pr; locConf = pendConf / 1000.0f;
      char t[16]; snprintf(t, sizeof(t), "%.2f", locG * pr.toFloat() / 1000.0f); locTotal = t; locHave = true;
      recordSale(lb, locG, pr, locTotal, locConf); evLog("sale", lb, pendConf, pendMargin, locG);
    } else { if (present) evLog("unsure", lb, pendConf, pendMargin, max(0L, lroundf(shownG()))); if (!priceTab.length()) { failShort = "No price list"; flog('W', "scale", "Standalone: no price list yet. Connect the scale to the app once so it can store the prices"); } }
    return;
  }
  resultPending = false;
  JsonDocument d; d["session"] = pendSession; d["label"] = labelOf(pendIdx);
  d["confidence"] = pendConf / 1000.0; d["margin"] = pendMargin / 1000.0; d["model_sha256"] = modelSha();
  addDiagJson(d, pendSnap);
  String body; serializeJson(d, body); String out;
  unsigned long tPost = millis();
  int code = httpCall("POST", "/api/device/scale/recognition", &body, out, 3);
  flog('I', "scale", "PERF post snap=%d recognition=%lu ms http=%d", pendSnap, millis() - tPost, code);
  onRecognitionReply(code, out, pendSnap);
}
void syncPrices() {
  if (!srvOk || millis() < srvFailUntil || (lastProd && millis() - lastProd < 120000) || snapBusy || imgState != IMG_IDLE) return;
  lastProd = millis(); String out; int code = httpCall("GET", "/api/device/products", nullptr, out); if (code != 200) return;
  JsonDocument r; if (deserializeJson(r, out)) return;
  String t; for (JsonObject o : r.as<JsonArray>()) { if (!(o["active"] | 1)) continue; if (t.length()) t += ";"; t += String((const char*)(o["id"] | "")) + "=" + String((const char*)(o["price_kg"] | "")); }
  if (t.length() && t != priceTab) { priceTab = t; cfgp.putString("prices", t); Serial.println("{\"ev\":\"prices\",\"ok\":true}"); flog('I', "scale", "Price list updated from the app"); }
}

// ---- stand-alone memory ------------------------------------------------------------------------------------------
// Sales made while the app is not reachable are kept in the scale's flash (small, survives power-off) and also appended to the SD card
// (long history, CSV). When the app is reachable again the pending sales are delivered once (the app ignores repeats). The scale has no
// clock: the app sends the time with every reply; before that, times are estimates and are corrected as soon as the app answers.
String bootId, obox, sdQs, sdQe;                          // obox = pending sales "key,epoch,ms,fix,product,grams,price,total;..."
unsigned long epochSync = 0, msSync = 0, lastEpochSave = 0, saleSeq = 0, sdQAt = 0, sdFailUntil = 0, lastObox = 0; bool timeSynced = false;
String lastSaleP; long lastSaleG = 0; unsigned long lastSaleT = 0;
unsigned long epochNow(bool &fix) {
  if (timeSynced) { fix = true; return epochSync + (millis() - msSync) / 1000UL; }
  fix = false; return prefs.getULong("ep", 0) + millis() / 1000UL;
}
void noteTime(unsigned long ep) {
  epochSync = ep; msSync = millis(); timeSynced = true;
  if (!lastEpochSave || millis() - lastEpochSave > 300000UL) { lastEpochSave = millis() | 1; prefs.putULong("ep", ep); }
}
void sdPut(bool sales, const String& line) { String &q = sales ? sdQs : sdQe; if (q.length() < 1800) q += line + "\n"; sdQAt = millis(); }
void sdLoop() {                                           // write the queued lines when nothing is being weighed (a mount takes a moment)
  if (!(sdQs.length() || sdQe.length()) || millis() < sdFailUntil) return;
  if (present && millis() - sdQAt < 6000) return;
  bool ok = SD.begin(SD_CS, SPI, 4000000);
  if (ok) {
    if (!SD.exists("/MassVision")) SD.mkdir("/MassVision");
    for (int w = 0; w < 2 && ok; w++) {
      String &q = w ? sdQe : sdQs; if (!q.length()) continue;
      const char* path = w ? "/MassVision/events.csv" : "/MassVision/sales.csv";
      bool isNew = !SD.exists(path);
      File f = SD.open(path, FILE_APPEND);
      if (!f) { ok = false; break; }
      if (isNew) f.print(w ? "epoch,fix,what,label,conf,margin,grams\n" : "epoch,fix,key,product,grams,price_kg,total,conf\n");
      ok = f.print(q) == q.length(); f.close(); if (ok) q = "";
    }
    SD.end();
  }
  digitalWrite(SD_CS, HIGH);
  if (!ok) { sdFailUntil = millis() + 120000UL; if (sdQs.length() > 1500) sdQs = ""; if (sdQe.length() > 1500) sdQe = ""; }
}
void evLog(const char* what, const char* label, int conf, int margin, long g) {
  bool fix; unsigned long ep = epochNow(fix);
  sdPut(false, String(ep) + "," + String(fix ? 1 : 0) + "," + what + "," + label + "," + String(conf) + "," + String(margin) + "," + String(g));
}
void recordSale(const char* pid, long g, const String& price, const String& total, float conf) {
  if (lastSaleP == pid && millis() - lastSaleT < 10000UL && labs(g - lastSaleG) <= max(10L, (long)(0.06f * g))) { lastSaleT = millis(); return; }   // same item lifted and put back
  lastSaleP = pid; lastSaleG = g; lastSaleT = millis();
  bool fix; unsigned long ep = epochNow(fix);
  String key = bootId + "-" + String(++saleSeq);
  obox += String(obox.length() ? ";" : "") + key + "," + String(ep) + "," + String(millis()) + "," + String(fix ? 1 : 0) + "," + pid + "," + String(g) + "," + price + "," + total;
  while (obox.length() > 3300) { int c = obox.indexOf(';'); if (c < 0) { obox = ""; break; } obox = obox.substring(c + 1); }
  cfgp.putString("ob", obox);
  if (fix && millis() - lastEpochSave > 60000UL) { lastEpochSave = millis() | 1; prefs.putULong("ep", ep); }
  sdPut(true, String(ep) + "," + String(fix ? 1 : 0) + "," + key + "," + pid + "," + String(g) + "," + price + "," + total + "," + String(conf, 2));
  flog('I', "scale", "Sale kept on the scale: %s %ld g = %s SAR (goes to the app when it is reachable)", pid, g, total.c_str());
}
void syncOutbox() {                                       // deliver pending stand-alone sales to the app
  if (!obox.length() || !srvOk || present || millis() < srvFailUntil || millis() - lastObox < 15000UL || snapBusy || imgState != IMG_IDLE || resultPending) return;
  lastObox = millis();
  JsonDocument d; JsonArray a = d["sales"].to<JsonArray>(); int n = 0, from = 0;
  while (from < (int)obox.length() && n < 20) {
    int to = obox.indexOf(';', from); if (to < 0) to = obox.length();
    String rec = obox.substring(from, to); from = to + 1;
    String f[8]; int k = 0, st = 0;
    for (int i = 0; i <= (int)rec.length() && k < 8; i++) if (i == (int)rec.length() || rec[i] == ',') { f[k++] = rec.substring(st, i); st = i + 1; }
    if (k < 8) continue;
    unsigned long ep = strtoul(f[1].c_str(), nullptr, 10), ms = strtoul(f[2].c_str(), nullptr, 10); bool fix = f[3] == "1";
    if (!fix && timeSynced && f[0].startsWith(bootId) && msSync >= ms) { ep = epochSync - (msSync - ms) / 1000UL; fix = true; }   // made earlier in this start: the exact time is known now
    JsonObject o = a.add<JsonObject>(); o["k"] = f[0]; o["t"] = ep; o["fix"] = fix ? 1 : 0; o["p"] = f[4]; o["g"] = f[5].toInt(); o["pr"] = f[6]; o["tot"] = f[7]; n++;
  }
  if (!n) { obox = ""; cfgp.putString("ob", obox); return; }
  String body; serializeJson(d, body); String out;
  int code = httpCall("POST", "/api/device/scale/offline", &body, out);
  noteSrv(code >= 200 && code < 300);
  if (code < 200 || code >= 300) return;
  JsonDocument r; if (deserializeJson(r, out)) return;
  String rest; int from2 = 0, gone = 0;
  while (from2 < (int)obox.length()) {
    int to = obox.indexOf(';', from2); if (to < 0) to = obox.length();
    String rec = obox.substring(from2, to); from2 = to + 1;
    String key = rec.substring(0, rec.indexOf(',')); bool done = false;
    for (JsonVariant v : r["done"].as<JsonArray>()) if (key == (const char*)(v | "")) { done = true; break; }
    if (done) gone++; else rest += String(rest.length() ? ";" : "") + rec;
  }
  obox = rest; cfgp.putString("ob", obox);
  flog('I', "scale", "Delivered %d sale(s) made while the app was away", gone);
}
void netLoop() {
  if (!wifiWanted || !haveNet()) return;
  if (switchAt && millis() > switchAt) { switchAt = 0; lastWifiTry = 0; WiFi.disconnect(); }     // leave the current network so the scan below can join the requested one
  bool up = WiFi.status() == WL_CONNECTED;
  static bool wasUp = false;
  if (up != wasUp) { wasUp = up; if (up) { Serial.printf("{\"ev\":\"net\",\"up\":true,\"ssid\":\"%s\",\"ip\":\"%s\",\"ch\":%d,\"rssi\":%d}\n", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str(), WiFi.channel(), WiFi.RSSI()); flog('I', "scale", "Wi-Fi connected: %s, %s, %d dBm", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str(), WiFi.RSSI()); } else { srvOk = false; Serial.println("{\"ev\":\"net\",\"up\":false}"); flog('W', "scale", "Wi-Fi lost"); } }
  unsigned long now = millis();
  static bool probing = false, stayLogged = false;
  if (up) {
    if (srvOk) { srvDownSince = 0; avoidNet = -1; probing = false; stayLogged = false; }
    else {
      if (!srvDownSince) srvDownSince = now;
      if (probing) {                                   // looking (without disconnecting) for another remembered network
        int n = WiFi.scanComplete();
        if (n != WIFI_SCAN_RUNNING) {
          probing = false; scanBusy = false; int other = -1;
          for (int i = 0; i < n; i++) for (int j = 0; j < nNets; j++) if (j != activeNet && WiFi.SSID(i) == nets[j].ssid) other = j;
          WiFi.scanDelete(); srvDownSince = now;       // look again in 40 s if nothing changes
          if (other >= 0) { flog('W', "scale", "The app is not reachable on '%s': switching to '%s'", wifiSsid.c_str(), nets[other].ssid.c_str()); avoidNet = activeNet; lastWifiTry = 0; WiFi.disconnect(); }
          else if (!stayLogged) { stayLogged = true; flog('W', "scale", "The app is not reachable on '%s' and no other remembered network is in range: staying (is the app running?)", wifiSsid.c_str()); }
        }
      } else if (nNets > 1 && now - srvDownSince > 40000 && !scanBusy) { probing = true; scanBusy = true; WiFi.scanNetworks(true, false, false, 120); }
    }
    return;
  }
  probing = false;
  if (!scanBusy) {
    if (snapBusy) return;
    if (lastWifiTry == 0 || now - lastWifiTry > 15000) { lastWifiTry = now; scanBusy = true; WiFi.scanNetworks(true, false, false, 120); }
  } else {
    int n = WiFi.scanComplete(); if (n == WIFI_SCAN_RUNNING) return;
    scanBusy = false; int found = -1, foundNet = -1, best = -1000;
    if (preferNet >= 0) {                                                      // the owner asked for this saved network
      for (int i = 0; i < n; i++) if (WiFi.SSID(i) == nets[preferNet].ssid) { found = i; foundNet = preferNet; best = WiFi.RSSI(i); break; }
      if (found < 0) flog('W', "scale", "The requested network '%s' is not in range: choosing another saved one", nets[preferNet].ssid.c_str());
      preferNet = -1;
    }
    for (int pass = 0; pass < 2 && found < 0; pass++)                 // first choice: any remembered network except the one that just failed
      for (int i = 0; i < n; i++) for (int j = 0; j < nNets; j++)
        if ((pass == 1 || j != avoidNet) && WiFi.SSID(i) == nets[j].ssid && WiFi.RSSI(i) > best) { best = WiFi.RSSI(i); found = i; foundNet = j; }
    if (found >= 0) {
      useNet(foundNet); cfgp.putInt("last", foundNet);
      flog('I', "scale", "Joining Wi-Fi '%s' (%d dBm), app at %s", wifiSsid.c_str(), best, serverUrl.c_str());
      WiFi.begin(wifiSsid.c_str(), wifiPass.c_str(), WiFi.channel(found), WiFi.BSSID(found));
    }
    else { esp_wifi_set_channel(homeCh, WIFI_SECOND_CHAN_NONE); static unsigned long lastMiss = 0; if (millis() - lastMiss > 60000) { lastMiss = millis(); flog('W', "scale", "None of the %d remembered Wi-Fi networks is in range (2.4 GHz only). Last tried: '%s'", nNets, wifiSsid.c_str()); } }        // network not around: stay on the camera link's channel
    WiFi.scanDelete();
  }
}

// ---------- display (portrait 128 x 160, MassVision look: lime #d8ed28 on ink black) ----------
uint16_t cGreen, cGray, cYel, cRed, cCyan, cDark;                 // cGreen is the brand lime
String lastKey; unsigned long lastUi = 0; int lastStat = -1;
String cap(String s) { if (s.length()) s[0] = toupper(s[0]); return s; }
void txt(int x, int y, int sz, uint16_t col, const String& s) { tft.setTextSize(sz); tft.setTextColor(col, ST77XX_BLACK); tft.setCursor(x, y); tft.print(s); }
void txtbg(int x, int y, int sz, uint16_t col, uint16_t bg, const String& s) { tft.setTextSize(sz); tft.setTextColor(col, bg); tft.setCursor(x, y); tft.print(s); }
void ctxt(int y, int sz, uint16_t col, const String& s) { int w = (int)s.length() * 6 * sz; int x = (tft.width() - w) / 2; if (x < 0) x = 0; txt(x, y, sz, col, s); }
// long names are shortened so they fit the narrow screen: "Bell pepper" -> "Bell pepp.", "Sweetpotato" -> "Sw.potato"
String shortName(String n, int maxc) {
  n.trim(); String l = n; l.toLowerCase();
  if (l == "bell pepper") return "Bell pepp."; if (l == "chilli pepper") return "Chilli"; if (l == "sweetpotato") return "Sw.potato"; if (l == "watermelon") return "Watermel.";
  n = cap(n); if ((int)n.length() <= maxc) return n;
  int sp = n.indexOf(' '); if (sp > 0 && sp <= maxc) return n.substring(0, sp);
  return n.substring(0, maxc - 1) + ".";
}
int statBits() { return (WiFi.status() == WL_CONNECTED ? 1 : 0) | (srvOk ? 2 : 0) | (linkUp ? 4 : 0); }
void fillTrap(int cx, int y, int w1, int w2, int h, uint16_t col) {   // a trapezoid, wide edge on top
  tft.fillTriangle(cx - w1 / 2, y, cx + w1 / 2, y, cx + w2 / 2, y + h, col);
  tft.fillTriangle(cx - w1 / 2, y, cx + w2 / 2, y + h, cx - w2 / 2, y + h, col);
}
void drawMark(int cx, int y, int w, uint16_t col) {                    // the MassVision mark: three bars cut from one cone, height = 0.86 w
  const float rows[3][2] = {{1.00f, .80f}, {.72f, .52f}, {.44f, .24f}};
  int h = (int)(0.225f * w + .5f), gap = (int)(0.092f * w + .5f);
  for (int i = 0; i < 3; i++) fillTrap(cx, y + i * (h + gap), (int)(rows[i][0] * w), (int)(rows[i][1] * w), h - 1, col);
}
void topBar() {                                          // mark + name on the left, W(i-Fi) S(er)V(er) C(amera) lights on the right
  int W = tft.width();
  tft.fillRect(0, 0, W, 12, cDark);
  drawMark(9, 2, 11, cGreen);
  tft.drawRGBBitmap(19, (12 - WM_TOP_H) / 2, WM_TOP, WM_TOP_W, WM_TOP_H);
  txtbg(W - 46, 2, 1, WiFi.status() == WL_CONNECTED ? cGreen : cRed, cDark, "W");     // W = Wi-Fi
  txtbg(W - 34, 2, 1, srvOk ? cGreen : cRed, cDark, "SV");                             // SV = the server
  txtbg(W - 14, 2, 1, linkUp ? cGreen : cRed, cDark, "C");                             // C = camera board
}
void drawIcon(const String& id, int y) {                 // centred 56x56 picture, or a lime badge with the first letter
  int x = (tft.width() - ICON_W) / 2;
  for (int i = 0; i < NICONS; i++) if (id == kIcons[i].id) { tft.drawRGBBitmap(x, y, kIcons[i].data, ICON_W, ICON_H); return; }
  tft.fillCircle(tft.width() / 2, y + ICON_H / 2, ICON_H / 2 - 2, cGreen);
  char ch[2] = {id.length() ? (char)toupper(id[0]) : '?', 0};
  tft.setTextSize(4); tft.setTextColor(ST77XX_BLACK, cGreen); tft.setCursor(tft.width() / 2 - 12, y + ICON_H / 2 - 14); tft.print(ch);
}
void barPct(int x, int y, int w, int h, int pct, uint16_t col) {
  tft.drawRect(x, y, w, h, cGray); tft.fillRect(x + 1, y + 1, w - 2, h - 2, ST77XX_BLACK);
  tft.fillRect(x + 1, y + 1, (w - 2) * constrain(pct, 0, 100) / 100, h - 2, col);
}
void scrStart() { tft.fillRect(0, 12, tft.width(), tft.height() - 12, ST77XX_BLACK); tft.setTextWrap(false); topBar(); }   // the top bar is repainted over itself: no full-screen black flash
void updResult(float grams, const String& price, const String& total) {      // weight line + total only (no full redraw when the number changes)
  tft.fillRect(0, 95, tft.width(), 9, ST77XX_BLACK); char d[32]; snprintf(d, sizeof(d), "%.3f kg  %s/kg", grams / 1000.0f, price.c_str()); ctxt(95, 1, cGray, d);
  tft.fillRect(0, 118, tft.width(), 24, ST77XX_BLACK); txt(4, 118, 3, cGreen, total);
}
void scrResult(const String& id, const String& name, float grams, const String& price, const String& total, int confPct, bool offline) {
  scrStart(); drawIcon(id, 15);
  ctxt(75, 2, ST77XX_WHITE, shortName(name, 10));
  txt(4, 108, 1, cGray, "TOTAL (SAR)"); updResult(grams, price, total);
  if (offline) { char c[24]; snprintf(c, sizeof(c), "Match %d%% offline", confPct); ctxt(147, 1, cGray, c); }
  else if (confPct < 0) ctxt(147, 1, cGray, "Chosen by seller");
  else { char c[16]; snprintf(c, sizeof(c), "Match %d%%", confPct); txt(4, 147, 1, cGray, c); barPct(64, 146, 60, 9, confPct, confPct >= 85 ? cGreen : (confPct >= 70 ? cYel : cRed)); }
}
void scrWeighing() {                                     // logo + name + "Weighing"; only the number below changes
  scrStart(); drawMark(64, 14, 40, cGreen); tft.drawRGBBitmap((tft.width() - WM_BIG_W) / 2, 52, WM_BIG, WM_BIG_W, WM_BIG_H); ctxt(80, 1, cGreen, "Weighing...");
  ctxt(126, 2, cGray, "kg"); ctxt(148, 1, cGray, "Hold still");
}
void updWeighing(float g) { char w[10]; snprintf(w, sizeof(w), "%5.3f", max(0.0f, g) / 1000.0f); txt((tft.width() - 5 * 24) / 2, 92, 4, ST77XX_WHITE, w); }
String idW, idT, idL;                                      // what the "Checking" screen currently shows (only changed lines are repainted)
void scrIdentify() { scrStart(); drawIcon("camera", 18); ctxt(80, 2, cGreen, "Checking"); idW = idT = idL = "~"; }
void updIdentify(float g, int tries, bool link) {
  char w[16]; snprintf(w, sizeof(w), "%.3f kg", max(0.0f, g) / 1000.0f); String ws = w;
  if (ws != idW) { idW = ws; tft.fillRect(0, 102, tft.width(), 16, ST77XX_BLACK); ctxt(102, 2, ST77XX_WHITE, ws); }
  String ts = ""; if (tries > 1) { char t[24]; snprintf(t, sizeof(t), "try %d of %d", tries, maxTries()); ts = t; }
  if (ts != idT) { idT = ts; tft.fillRect(0, 128, tft.width(), 9, ST77XX_BLACK); if (ts.length()) ctxt(128, 1, cGray, ts); }
  String ls = link ? "" : "Camera link down";
  if (ls != idL) { idL = ls; tft.fillRect(0, 146, tft.width(), 9, ST77XX_BLACK); if (ls.length()) ctxt(146, 1, cRed, ls); }
}
void scrNotSure(const String& reason) {
  scrStart(); drawIcon("question", 16); ctxt(78, 2, ST77XX_WHITE, "Not sure");
  if (reason.length()) ctxt(100, 1, cGreen, reason);
  ctxt(116, 1, cGray, "Lift the item and"); ctxt(128, 1, cGray, "place it again.");
}
void scrPlace() { scrStart(); drawIcon("scale", 36); ctxt(102, 2, ST77XX_WHITE, "Place item"); ctxt(122, 1, cGray, "on the scale"); }
void scrTeach() { scrStart(); drawIcon("camera", 22); ctxt(84, 2, cGreen, "Teaching"); ctxt(106, 1, ST77XX_WHITE, "Taking photos for"); ctxt(118, 1, ST77XX_WHITE, "the camera model."); ctxt(136, 1, cGray, "Price paused briefly"); }
void scrUpdate() { scrStart(); drawIcon("scale", 22); ctxt(84, 2, cGreen, "Updating"); ctxt(106, 1, ST77XX_WHITE, "Leave the power on."); idT = "~"; }
void updUpdate() { String t = String((int)updPct); if (t == idT) return; idT = t; barPct(14, 126, tft.width() - 28, 10, updPct, cGreen); }
void scrSetup() { scrStart(); drawMark(64, 28, 46, cGreen); tft.drawRGBBitmap((tft.width() - WM_BIG_W) / 2, 70, WM_BIG, WM_BIG_W, WM_BIG_H); ctxt(96, 1, ST77XX_WHITE, "Not paired yet."); ctxt(110, 1, cGray, "Open the app:"); ctxt(122, 1, cGray, "Developer > Install"); }
void scrCalibrate() { scrStart(); drawIcon("scale", 16); ctxt(80, 2, cGreen, "Calibrate"); ctxt(102, 1, ST77XX_WHITE, "Use the app:"); ctxt(114, 1, ST77XX_WHITE, "Developer > Weight,"); ctxt(126, 1, ST77XX_WHITE, "then a known weight."); }
void scrError(const String& title, const String& l1, const String& l2) { scrStart(); drawIcon("question", 16); ctxt(80, 2, cRed, title); ctxt(104, 1, ST77XX_WHITE, l1); ctxt(116, 1, cGray, l2); }
// test pattern for choosing the screen direction: the green bar must be at the TOP and the text must read upright
void drawRotTest(int r) {
  int W = tft.width(), H = tft.height();
  tft.fillScreen(ST77XX_BLACK); tft.drawRect(0, 0, W, H, ST77XX_WHITE);
  tft.fillRect(1, 1, W - 2, 20, cGreen); tft.setTextSize(2); tft.setTextColor(ST77XX_BLACK, cGreen); tft.setCursor(6, 4); tft.print("TOP");
  tft.fillTriangle(W / 2, 28, W / 2 - 14, 54, W / 2 + 14, 54, ST77XX_WHITE);
  txt(6, H / 2 - 6, 2, ST77XX_WHITE, "Rotation");
  char n[24]; snprintf(n, sizeof(n), "%d %s", r, (r % 2 == 0) ? "portrait" : "wide"); txt(6, H / 2 + 16, 2, cYel, n);
  txt(6, H - 34, 1, cGray, "Is this text upright?");
  tft.fillRect(1, H - 14, W - 2, 13, cRed); tft.setTextSize(1); tft.setTextColor(ST77XX_WHITE, cRed); tft.setCursor(6, H - 11); tft.print("BOTTOM");
}
void drawDemo(int i) {                                   // sample data for every screen (no real sale involved)
  switch (i) {
    case 0: scrResult("banana", "banana", 142, "9.00", "1.28", 93, false); break;
    case 1: scrResult("apple", "apple", 215, "12.00", "2.58", 88, false); break;
    case 2: scrResult("orange", "orange", 198, "8.00", "1.58", 96, false); break;
    case 3: scrResult("tomato", "tomato", 310, "6.00", "1.86", 79, false); break;
    case 4: scrResult("cucumber", "cucumber", 180, "5.00", "0.90", 91, false); break;
    case 5: scrResult("bell-pepper", "bell pepper", 450, "14.00", "6.30", -1, false); break;
    case 6: scrWeighing(); updWeighing(142); break;
    case 7: scrIdentify(); updIdentify(142, 2, true); break;
    case 8: scrNotSure("Low match 41%"); break;
    case 9: scrPlace(); break;
    default: demoStep = -1; lastMode = -1; lastStat = -1; return;
  }
}
void ui() {
  static unsigned long lastFix = 0;                      // every 30 s re-send the two display settings a glitch could corrupt (colour inversion, direction)
  if (millis() - lastFix > 30000) { lastFix = millis(); tft.invertDisplay(prefs.getUChar("inv", 0) != 0); tft.setRotation(prefs.getUChar("rot", 0) & 3); }
  if (millis() < tftHold) return;
  if (tftHold) { tftHold = 0; lastMode = -1; }
  if (demoStep >= 0) { if (millis() >= demoAt) { int i = demoStep++; demoAt = millis() + 2600; drawDemo(i); } return; }
  if (millis() - lastUi < 250) return; lastUi = millis();
  int mode; String key, dyn; static unsigned long stableAt = 0; static String lastDyn;
  if (millis() > 6000 && millis() - lastW > 3000) { mode = 8; key = "sensor"; }              // the weight sensor stopped answering
  else if (updStep && (updStep == 9 || !present)) { mode = 9; key = "update"; }
  else if (!haveNet() && !calibrated) { mode = 0; key = "setup"; }
  else if (!calibrated) { mode = 1; key = "cal"; }
  else if (!autoOn && present) { mode = 7; key = "teach"; }
  else if (!present) { mode = 2; key = String("idle") + statBits(); }
  else if (srvOk && srvProduct.length() && srvProduct != "?" && srvName.length()) { mode = 5; key = srvName + srvPrice + srvSource + (int)lroundf(srvConf * 100); dyn = String(srvWeightG) + "|" + srvTotal; }
  else if (!srvOk && locHave) { mode = 5; key = locName + locPrice + "L"; dyn = String(locG) + "|" + locTotal; }
  else if (!stableHeld && !(lastMode == 4 && millis() - stableAt < 1500)) { mode = 3; key = "weigh"; }     // a short wobble of the weight does not switch screens back and forth
  else if (snapTries >= maxTries() && !snapBusy && !resultPending && !shotP.have && imgState == IMG_IDLE) { mode = 6; key = "retry" + failShort; }
  else { mode = 4; key = "id"; }
  if (stableHeld) stableAt = millis();
  bool full = (mode != lastMode) || (key != lastKey && mode != 3);
  int st = statBits();
  if (mode == 3) {
    if (full) { scrWeighing(); lastStat = st; }
    updWeighing(shownG());
    lastMode = mode; lastKey = key;
  } else if (full) {
    lastMode = mode; lastKey = key; lastStat = st;
    if (mode == 0) scrSetup();
    else if (mode == 1) scrCalibrate();
    else if (mode == 7) scrTeach();
    else if (mode == 2) scrPlace();
    else if (mode == 9) scrUpdate();
    else if (mode == 4) scrIdentify();
    else if (mode == 8) scrError("Sensor error", "No reading from the", "weight sensor (HX711)");
    else if (mode == 6) scrNotSure(failShort);
    else if (!srvOk) { scrResult(locName, locName, (float)locG, locPrice, locTotal, (int)lroundf(locConf * 100), true); lastDyn = dyn; }
    else { String id = srvProduct; id.toLowerCase(); id.replace(" ", "-"); scrResult(id, srvName, (float)srvWeightG, srvPrice, srvTotal, srvSource == "manual" ? -1 : (int)lroundf(srvConf * 100), false); lastDyn = dyn; }
  }
  if (mode == 9) updUpdate();
  if (mode == 4) updIdentify(shownG(), snapTries, linkUp);
  if (mode == 5 && !full && dyn != lastDyn) {                // only the weight / total changed: repaint just those two lines
    lastDyn = dyn;
    if (srvOk) { updResult((float)srvWeightG, srvPrice, srvTotal); } else updResult((float)locG, locPrice, locTotal);
  }
  if (st != lastStat) { lastStat = st; topBar(); }          // only the little W A C lights change: redraw just the top bar
}

// ---------- USB commands ----------
void provision(const String& js) {
  JsonDocument d; if (deserializeJson(d, js)) { Serial.println("FS:ERROR:invalid JSON"); return; }
  String ssid = d["ssid"] | "", pass = d["password"] | "", server = d["server"] | "", token = d["token"] | "", id = d["device_id"] | "";
  if (ssid.length() < 1 || ssid.length() > 32 || (pass.length() && pass.length() < 8) || pass.length() > 63 || !serverAllowed(server) || server.length() > 100 || token.length() < 30 || token.length() > 110 || id.length() < 3 || id.length() > 40) { Serial.println("FS:ERROR:invalid device settings"); return; }
  bool ok = cfgp.putString("token", token) > 0; ok = cfgp.putString("id", id) > 0 && ok;
  addNet(ssid, pass, server);
  for (int i = 0; i < nNets; i++) if (nets[i].ssid == ssid) cfgp.putInt("last", i);
  if (!ok) { Serial.println("FS:ERROR:storage failure"); return; }
  Serial.print("FS:OK:"); Serial.println(id); Serial.flush(); delay(300); ESP.restart();
}
void handleCmd(String c) {
  c.trim(); if (!c.length()) return;
  if (c == "FS?") Serial.println("FS:HELLO:scale:1");
  else if (c.startsWith("FS:CONFIG:")) provision(c.substring(10));
  else if (c.startsWith("FS:LINK:")) {
    uint8_t key[32];
    if (!SecureLink::parseKey(c.c_str() + 8, key) || cfgp.putBytes("lk", key, 32) != 32) { Serial.println("FS:ERROR:the key was not saved"); return; }
    Serial.println("FS:LINKED"); Serial.flush(); delay(300); ESP.restart();
  }
  else if (c == "tare" || c == "w:tare") { if (doTare()) Serial.println("FS:TARED"); }
  else if (c.startsWith("cal ")) { if (doCal(c.substring(4).toFloat())) Serial.println("FS:CALIBRATED"); }
  else if (c.startsWith("w:cal:")) doCal(c.substring(6).toFloat());
  else if (c == "w:calreset") { factor = 1; calibrated = false; prefs.putFloat("fac", 1.0f); prefs.putBool("cal", false); Serial.println("{\"ev\":\"calreset\",\"ok\":true}"); }
  else if (c.startsWith("w:setcal:")) { float f = c.substring(9).toFloat(); if (f != 0) { factor = f; calibrated = true; prefs.putFloat("fac", f); prefs.putBool("cal", true); Serial.printf("{\"ev\":\"cal\",\"ok\":true,\"factor\":%.4f}\n", f); } }
  else if (c == "w:stream:1") streamW = true; else if (c == "w:stream:0") streamW = false;
  else if (c.startsWith("thr:")) { thrCounts = max(1L, (long)(c.substring(4).toFloat() * (calibrated ? fabsf(factor) : 1.0f))); prefs.putLong("thr", thrCounts); }
  else if (c == "wifi:forget") { cfgp.clear(); Serial.println("FS:FORGOT"); delay(200); ESP.restart(); }
  else if (c == "status")
    Serial.printf("{\"ev\":\"status\",\"fw\":\"" FW_NAME "\",\"cal\":%s,\"factor\":%.4f,\"offset\":%ld,\"g\":%.1f,\"present\":%s,\"stable\":%s,\"wifi\":%s,\"ssid\":\"%s\",\"ip\":\"%s\",\"ch\":%d,\"rssi\":%d,\"server\":\"%s\",\"srvOk\":%s,\"link\":%s,\"camTemp\":%.1f,\"session\":\"%s\",\"tries\":%d,\"nets\":\"%s\"}\n",
      calibrated ? "true" : "false", factor, offsetRaw, gNow, present ? "true" : "false", stableHeld ? "true" : "false",
      WiFi.status() == WL_CONNECTED ? "true" : "false", wifiSsid.c_str(), WiFi.localIP().toString().c_str(), WiFi.channel(), WiFi.RSSI(), serverUrl.c_str(),
      srvOk ? "true" : "false", linkUp ? "true" : "false", camTempX10 / 10.0, srvSession.c_str(), snapTries, netNames().c_str());
  else if (c == "snap:now") { nextSnapAt = 0; snapTries = 0; snapQ = 0; testRaw = false; if (!snapBusy) startSnap(); }
  else if (c.startsWith("tft:inv:")) { int v = c.substring(8).toInt() ? 1 : 0; tft.invertDisplay(v); prefs.putUChar("inv", (uint8_t)v); lastMode = -1; }
  else if (c == "tft:demo") { demoStep = 0; demoAt = 0; }
  else if (c.startsWith("tft:rot:")) { int r = c.substring(8).toInt() & 3; tft.setRotation(r); prefs.putUChar("rot", (uint8_t)r); drawRotTest(r); tftHold = millis() + 9000; Serial.printf("{\"ev\":\"rot\",\"rot\":%d}\n", r); }
  else if (c.startsWith("tft:text:")) { tft.fillScreen(ST77XX_BLACK); txt(4, 6, 2, ST77XX_WHITE, c.substring(9)); lastMode = -1; }
  else Serial.println("{\"ev\":\"error\",\"err\":\"unknown command\"}");
}

void setup() {
  Serial.begin(115200);
  pinMode(SD_CS, OUTPUT); digitalWrite(SD_CS, HIGH);       // microSD reader shares the SPI bus: keep it deselected
  tft.initR(INITR_BLACKTAB); prefs.begin("scale", false); tft.setSPISpeed(8000000); tft.invertDisplay(prefs.getUChar("inv", 0) != 0); tft.setRotation(prefs.getUChar("rot", 0) & 3);   // direction is kept in flash (0 = portrait, chosen by the owner)
  cGreen = tft.color565(216, 237, 40); cGray = tft.color565(150, 156, 142); cYel = tft.color565(250, 190, 40); cRed = tft.color565(248, 100, 100); cCyan = tft.color565(255, 255, 255); cDark = tft.color565(34, 36, 38);
  tftNamesSplash();
  prefs.begin("scale", false);
  offsetRaw = prefs.getLong("off", 0); savedOff = offsetRaw; factor = prefs.getFloat("fac", 1.0f); calibrated = prefs.getBool("cal", false); if (factor == 0) factor = 1.0f;
  thrCounts = prefs.getLong("thr", 2000); stabCounts = prefs.getLong("stab", 150);
  cfgp.begin("freshscale", false);
  devToken = cfgp.getString("token", ""); devId = cfgp.getString("id", "");
  loadNets(); if (nNets > 0) { int l = cfgp.getInt("last", 0); useNet(l >= 0 && l < nNets ? l : 0); }
  priceTab = cfgp.getString("prices", "");
  { char b[9]; snprintf(b, sizeof(b), "%08x", (unsigned)esp_random()); bootId = b; }
  obox = cfgp.getString("ob", "");                         // sales made earlier that the app has not received yet
  weighFast = prefs.getBool("wfast", true);                 // the weighing mode chosen in the app is remembered, so it also applies when the scale runs alone
  { String rs = cfgp.getString("roi", ""); int a, bb, c2; if (sscanf(rs.c_str(), "%d,%d,%d", &a, &bb, &c2) == 3) { roiCx = a; roiCy = bb; roiSz = c2; } }
  scale.begin(HX_DT, HX_SCK);
  WiFi.mode(WIFI_STA); WiFi.disconnect(); WiFi.setAutoReconnect(false); WiFi.persistent(false);
  linkInit();
  netStart(); configTime(0, 0, "pool.ntp.org", "time.cloudflare.com");
  Serial.println("{\"ev\":\"boot\",\"ok\":true,\"fw\":\"" FW_NAME "\"}");
  flog('I', "scale", "Started (%s). %s, %s", FW_NAME, calibrated ? "calibrated" : "NOT calibrated", haveNet() ? "Wi-Fi configured" : "Wi-Fi not set up yet");
  for (int i = 0; i < nNets; i++) flog('I', "scale", "Remembered network %d: '%s' (app at %s)", i + 1, nets[i].ssid.c_str(), nets[i].srv.c_str());
  { esp_reset_reason_t rr = esp_reset_reason();                       // why did the board start? (brownout = the power supply dipped)
    const char* why = rr == ESP_RST_POWERON ? "power switched on" : rr == ESP_RST_SW ? "software restart" : rr == ESP_RST_PANIC ? "CRASH (program error)" : rr == ESP_RST_BROWNOUT ? "BROWNOUT (power dip)" :
                      (rr == ESP_RST_INT_WDT || rr == ESP_RST_TASK_WDT || rr == ESP_RST_WDT) ? "watchdog (program stuck)" : rr == ESP_RST_EXT ? "reset button" : "other";
    flog(rr == ESP_RST_BROWNOUT || rr == ESP_RST_PANIC ? 'W' : 'I', "scale", "Start reason: %s", why); }
  evLog("boot", "", 0, 0, 0);
  while (millis() < 5000) delay(20);                                   // the logo stays 5 seconds, like a phone
  { esp_task_wdt_config_t twdt = {.timeout_ms = 20000, .idle_core_mask = 0, .trigger_panic = true};       // if the program ever freezes, restart within 20 s (and say so in the log)
    if (esp_task_wdt_init(&twdt) == ESP_ERR_INVALID_STATE) esp_task_wdt_reconfigure(&twdt);
    esp_task_wdt_add(NULL); }
}

void loop() {
  esp_task_wdt_reset();
  while (Serial.available()) { char ch = (char)Serial.read(); if (ch == '\n') { handleCmd(cmdBuf); cmdBuf = ""; } else if (cmdBuf.length() < 1100) cmdBuf += ch; }
  sampleWeight();
  measLoop();
  superviseLink();
  netLoop();
  snapLoop();
  sendResult();
  sendShot();
  imgLoop();
  deferLoop();
  updateLoop();
  confirmFirmware();
  perfLoop();
  warmLoop();
  flushCmdResult();
  postWeight();
  syncPrices();
  syncOutbox();
  sdLoop();
  maybeSnap();
  ui();
  if (rebootAt && millis() > rebootAt && (!cres.have || millis() > rebootAt + 5000)) ESP.restart();
}
