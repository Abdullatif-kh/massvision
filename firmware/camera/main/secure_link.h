// Encrypted messages between the two boards. The same file is used by both (CI checks that the copies are identical).
//
//   on the air :  0xE5 | sender's start number (8) | counter (4) | encrypted: { my challenge (4), your challenge (4), message } | tag (16)
//
// AES-256-GCM with one key that both boards receive over the USB cable (FS:LINK:<64 hex digits>). Without the key a message can be neither
// read, changed nor invented. Recorded messages are useless too: inside a session every counter is accepted once, and a board that has
// (re)started is only believed after it has answered this board's current challenge.
#pragma once
#include <cstddef>
#include <cstdint>
#include <cstring>
#include "mbedtls/gcm.h"

class SecureLink {
 public:
  static constexpr size_t kOverhead = 1 + 12 + 8 + 16, kMaxPacket = 250, kMaxText = kMaxPacket - kOverhead;   // 250 bytes = limit of ESP-NOW
  enum Result { DROP, MESSAGE, GREET };             // GREET: genuine, but not proven fresh. Answer with an empty message, the other side then proves itself.
  typedef void (*Random)(void*, size_t);

  bool begin(const uint8_t key[32], Random random) {
    random_ = random; random_(boot_, 8); random_(&mine_, 4);
    mbedtls_gcm_init(&out_); mbedtls_gcm_init(&in_);
    on_ = !mbedtls_gcm_setkey(&out_, MBEDTLS_CIPHER_ID_AES, key, 256) && !mbedtls_gcm_setkey(&in_, MBEDTLS_CIPHER_ID_AES, key, 256);
    return on_;
  }
  bool on() const { return on_; }

  // Returns the length of the packet, 0 if it cannot be sent. Two tasks may send: hold a lock around it.
  size_t seal(const void* text, size_t n, uint8_t packet[kMaxPacket]) {
    if (!on_ || n > kMaxText || sent_ == UINT32_MAX) return 0;
    uint8_t plain[kMaxPacket]; const uint32_t mine = mine_, theirs = theirs_; memcpy(plain, &mine, 4); memcpy(plain + 4, &theirs, 4); if (n) memcpy(plain + 8, text, n);
    ++sent_; packet[0] = kMagic; memcpy(packet + 1, boot_, 8); memcpy(packet + 9, &sent_, 4);
    return mbedtls_gcm_crypt_and_tag(&out_, MBEDTLS_GCM_ENCRYPT, n + 8, packet + 1, 12, packet, 1, plain, packet + 13, 16, packet + 21 + n) ? 0 : n + kOverhead;
  }

  // Only the radio's receive callback calls this. `text` needs room for kMaxPacket bytes.
  Result open(const uint8_t* packet, size_t len, uint8_t* text, size_t& n) {
    n = 0;
    if (!on_ || len < kOverhead || len > kMaxPacket || packet[0] != kMagic || !memcmp(packet + 1, boot_, 8)) return DROP;     // the last: an echo of my own message
    if (mbedtls_gcm_auth_decrypt(&in_, len - 29, packet + 1, 12, packet, 1, packet + len - 16, 16, packet + 13, plain_)) return DROP;
    uint32_t count, challenge, answer; memcpy(&count, packet + 9, 4); memcpy(&challenge, plain_, 4); memcpy(&answer, plain_ + 4, 4);
    if (known_ && !memcmp(packet + 1, peer_, 8)) {
      if (!fresh(count)) return DROP;
    } else if (answer == mine_) {                    // it knows the current challenge: a real start of the other board
      memcpy(peer_, packet + 1, 8); known_ = true; last_ = count; window_ = 1; random_(&mine_, 4); met_ = true;
    } else { theirs_ = challenge; return GREET; }
    theirs_ = challenge; n = len - kOverhead; memcpy(text, plain_ + 8, n);
    return MESSAGE;
  }
  // True once after the other board has started: time to say hello instead of waiting for the next heartbeat
  bool met() { bool m = met_; met_ = false; return m; }

  // "9f3c…" (64 digits) to 32 bytes
  static bool parseKey(const char* hex, uint8_t key[32]) {
    for (int i = 0; i < 64; i++) {
      const char c = hex[i]; const int v = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
      if (v < 0) return false;
      key[i / 2] = i & 1 ? key[i / 2] | v : v << 4;
    }
    return hex[64] == 0;
  }

 private:
  static constexpr uint8_t kMagic = 0xE5;
  bool fresh(uint32_t c) {                           // each number once; up to 31 places out of order, because two tasks send
    if (c > last_) { const uint32_t d = c - last_; window_ = d > 31 ? 1 : (window_ << d) | 1; last_ = c; return true; }
    const uint32_t d = last_ - c;
    if (d > 31 || (window_ >> d & 1)) return false;
    window_ |= 1u << d; return true;
  }
  mbedtls_gcm_context out_, in_; Random random_ = nullptr;
  uint8_t boot_[8], peer_[8] = {}, plain_[kMaxPacket];
  uint32_t mine_ = 0, last_ = 0, window_ = 0, sent_ = 0; volatile uint32_t theirs_ = 0;
  bool on_ = false, known_ = false; volatile bool met_ = false;
};
