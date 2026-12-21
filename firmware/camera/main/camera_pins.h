#pragma once
// VERIFIED FOR THE OWNER'S ESP32-S3-WROOM N16R8 CAM + OV5640 (24-pin FPC).
// Source: Project report/HANDOFF_COMPLETE_AR.md section 5.5 and
// Project report/cam_top/cam_top.ino (successfully captured OV5640 JPEG).
// Internal camera connection; NO external camera GPIO wires required.
// NOT a generic pinout for every ESP32-S3 N16R8 module.
#define CAMERA_GPIO_VERIFIED 1
#define CAM_PWDN -1
#define CAM_RESET -1
#define CAM_XCLK 15
#define CAM_SDA 4
#define CAM_SCL 5
#define CAM_VSYNC 6
#define CAM_HREF 7
#define CAM_PCLK 13
#define CAM_D0 11
#define CAM_D1 9
#define CAM_D2 8
#define CAM_D3 10
#define CAM_D4 12
#define CAM_D5 18
#define CAM_D6 17
#define CAM_D7 16
