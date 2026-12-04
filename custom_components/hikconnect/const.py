DOMAIN = "hikconnect"
MANUFACTURER = "Hikvision"
PLATFORMS = ["lock", "sensor", "button", "binary_sensor", "alarm_control_panel", "camera", "switch", "select"]

# Default scan interval in minutes for the coordinator
DEFAULT_SCAN_INTERVAL_MINUTES = 30

# Indoor station alarm, scene and relays, there is no push for them (issue #86)
DEFAULT_INDOOR_STATION_SCAN_INTERVAL_SECONDS = 30
