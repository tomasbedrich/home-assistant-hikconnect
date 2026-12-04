DOMAIN = "hikconnect"
MANUFACTURER = "Hikvision"
PLATFORMS = ["lock", "sensor", "button", "binary_sensor", "alarm_control_panel", "camera", "switch", "select", "event"]

# Default scan interval in minutes for the coordinator
DEFAULT_SCAN_INTERVAL_MINUTES = 30

# Indoor station alarm, scene and relays, the push has no messages for them (issue #86)
DEFAULT_INDOOR_STATION_SCAN_INTERVAL_SECONDS = 30

# Push messages instead of polling the call status (issue #86)
DEFAULT_USE_PUSH = True
