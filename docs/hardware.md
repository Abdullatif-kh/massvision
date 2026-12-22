# Hardware guide

![Inside of the box](images/device-inside.webp)

New to this? The [step-by-step guide](../README.md#build-one-step-by-step) explains every wire. This page is the reference. The parts list is in the [README](../README.md#what-you-need). Everything runs at 3.3 V.

## Wiring

![Wiring diagram](images/wiring.webp)

**Scale board (ESP32-WROOM-32)**

| Module | Pin | ESP32 |
|---|---|---|
| HX711 | VCC | 3V3 |
| | GND | GND |
| | DT | GPIO 32 |
| | SCK | GPIO 33 |
| Screen | LED | 3V3 through 5.1 Ω |
| | SCK | GPIO 18 |
| | SDA | GPIO 23 |
| | A0 | GPIO 26 |
| | RESET | GPIO 25 |
| | CS | GPIO 27 |
| | GND | GND |
| | VCC | 3V3 |
| microSD (optional) | CS | GPIO 5 |
| | MOSI | GPIO 23, shared with the screen |
| | MISO | GPIO 19 |
| | SCK | GPIO 18, shared with the screen |

**Load cell to HX711:** red to E+, black to E−, white to A−, green to A+. If the weight counts backwards, calibration takes care of it.

**Camera board (ESP32-S3):** nothing to wire. The camera clips into its connector and the board only needs USB power.

> **Check the screen's VCC and GND twice.** They are the last two pins and swapping them destroys the screen.

## Building it

1. Screw the load cell between its two plates. The arrow on the bar points down, and nothing but the bar may carry the upper plate.
2. Cut a round hole in the lid for the plate and a window for the screen. The bowl must not touch the box.
3. Fix the camera board to the arm, looking straight down. The height is right when the rim of the bowl just touches the top and bottom of the picture in **Developer > Camera**.
4. Give each board its own USB cable. The camera board draws the most.

The case is cardboard with printed paper, chosen to save money. Any box works as long as the platform moves freely.

## If something is odd

| You see | Try |
|---|---|
| Weight jumps or drifts | Check the four thin wires of the load cell where they meet the HX711. Ours came loosely attached and were the cause |
| "The weight sensor is not answering" | DT and SCK swapped, or no 3.3 V on the module |
| Screen dim or flickering | Loose power wires. Keep VCC, GND and LED short |
| Half the breadboard has no power | On an MB-102 the power rails are split in the middle: bridge them |
| "The camera board does not answer" | Its power. Both boards use 2.4 GHz, keep them within a few metres |
| Camera board very warm | 56 to 67 °C is normal here. Leave it in open air |
