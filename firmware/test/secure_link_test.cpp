// Runs on a computer:  g++ -std=c++17 firmware/test/secure_link_test.cpp -lmbedcrypto -o link_test && ./link_test
#include "../massvision_scale/secure_link.h"
#include <cstdio>
#include <cstdlib>
#include <random>
#include <string>
#include <vector>
static std::mt19937 rng(7);
static void rnd(void* p, size_t n) { for (size_t i = 0; i < n; i++) ((uint8_t*)p)[i] = rng(); }
static int failed = 0;
#define CHECK(x) do { if (!(x)) { printf("FAILED line %d: %s\n", __LINE__, #x); failed = 1; } } while (0)
typedef std::vector<uint8_t> Packet;
static Packet seal(SecureLink& l, const std::string& s) { uint8_t p[250]; size_t n = l.seal(s.data(), s.size(), p); return Packet(p, p + n); }
static SecureLink::Result open(SecureLink& l, const Packet& p, std::string& s) { uint8_t t[250]; size_t n; auto r = l.open(p.data(), p.size(), t, n); s.assign((char*)t, n); return r; }
static bool gets(SecureLink& l, const Packet& p, const std::string& want) { std::string s; return open(l, p, s) == SecureLink::MESSAGE && s == want; }
static bool refuses(SecureLink& l, const Packet& p) { std::string s; return open(l, p, s) != SecureLink::MESSAGE; }
// What the firmware does: a message that is not proven fresh is answered with an empty one, and the scale repeats its heartbeat at once
static void meet(SecureLink& scale, SecureLink& cam) {
  std::string s; CHECK(open(cam, seal(scale, "HB:1:6"), s) == SecureLink::GREET);
  CHECK(open(scale, seal(cam, ""), s) == SecureLink::MESSAGE); CHECK(scale.met()); CHECK(!scale.met());
  CHECK(gets(cam, seal(scale, "HB:2:6"), "HB:2:6"));
}
int main() {
  uint8_t key[32], other[32];
  CHECK(SecureLink::parseKey("000102030405060708090a0b0c0d0e0f101112131415161718191A1B1C1D1E1F", key)); CHECK(key[31] == 31 && key[16] == 16);
  CHECK(!SecureLink::parseKey("00", other)); CHECK(!SecureLink::parseKey("zz0102030405060708090a0b0c0d0e0f101112131415161718191A1B1C1D1E1F", other));
  memcpy(other, key, 32); other[5] ^= 1;
  SecureLink scale, cam, thief; scale.begin(key, rnd); cam.begin(key, rnd); thief.begin(other, rnd);
  meet(scale, cam);
  // normal traffic, and the largest message in use: a 204-byte piece of a picture
  CHECK(gets(scale, seal(cam, "RES:4:2:980:950"), "RES:4:2:980:950"));
  const std::string chunk(204, '\xD1'); const Packet big = seal(cam, chunk); CHECK(big.size() <= 250); CHECK(gets(scale, big, chunk));
  CHECK(seal(cam, std::string(214, 'x')).empty());
  // not readable, not changeable, not repeatable, not without the key
  Packet p = seal(cam, "RES:5:0:990:980"); CHECK(std::string(p.begin(), p.end()).find("RES") == std::string::npos);
  for (size_t i = 0; i < p.size(); i++) { Packet q = p; q[i] ^= 1; CHECK(refuses(scale, q)); }
  CHECK(gets(scale, p, "RES:5:0:990:980")); CHECK(refuses(scale, p)); CHECK(refuses(cam, p)); CHECK(refuses(scale, big));
  CHECK(refuses(scale, seal(thief, "RES:6:0:999:999"))); CHECK(refuses(scale, Packet{'R', 'E', 'S', ':'})); CHECK(refuses(scale, Packet(300, 0xE5)));
  // two tasks send: order may change a little
  Packet a = seal(cam, "a"), b = seal(cam, "b"), c = seal(cam, "c"); CHECK(gets(scale, c, "c")); CHECK(gets(scale, a, "a")); CHECK(gets(scale, b, "b")); CHECK(refuses(scale, a)); CHECK(refuses(scale, b));
  // the camera restarts: linked again within one heartbeat, everything recorded before is refused
  Packet old = seal(cam, "RES:7:1:990:980"); SecureLink cam2; cam2.begin(key, rnd); meet(scale, cam2);
  CHECK(refuses(scale, old)); CHECK(refuses(scale, big)); CHECK(gets(scale, seal(cam2, "HBA:3:6"), "HBA:3:6"));
  // the scale restarts
  Packet snap = seal(scale, "SNAP:8:0"); SecureLink scale2; scale2.begin(key, rnd); meet(scale2, cam2);
  CHECK(refuses(cam2, snap)); CHECK(gets(cam2, seal(scale2, "SNAP:9:0"), "SNAP:9:0")); CHECK(gets(scale2, seal(cam2, "ACK:9"), "ACK:9"));
  // a flood of recorded messages does not break the link
  for (int i = 0; i < 200; i++) { refuses(scale2, old); refuses(cam2, snap); } CHECK(gets(cam2, seal(scale2, "HB:4:6"), "HB:4:6")); CHECK(gets(scale2, seal(cam2, "HBA:4:6"), "HBA:4:6"));
  // long run with one message in five lost
  int got = 0; for (int i = 0; i < 20000; i++) { Packet q = seal(cam2, "x"); if (rng() % 5) got += gets(scale2, q, "x"); else got++; } CHECK(got == 20000);
  puts(failed ? "FAILED" : "secure link: all checks passed"); return failed;
}
