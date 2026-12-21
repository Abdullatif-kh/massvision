idf_component_register(SRCS "main.cpp" INCLUDE_DIRS "." REQUIRES esp_wifi esp_event esp_netif nvs_flash mbedtls driver esp_timer esp-tflite-micro esp32-camera EMBED_FILES "model.tflite")
