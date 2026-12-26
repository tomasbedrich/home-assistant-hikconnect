DOMAIN = "hikconnect"
MANUFACTURER = "Hikvision"
PLATFORMS = ["lock", "sensor", "button", "binary_sensor", "alarm_control_panel", "camera", "switch", "select", "event"]

# Default scan interval in minutes for the coordinator
DEFAULT_SCAN_INTERVAL_MINUTES = 30

# Indoor station alarm, scene and relays, the push has no messages for them (issue #86)
DEFAULT_INDOOR_STATION_SCAN_INTERVAL_SECONDS = 30

# Push messages instead of polling the call status (issue #86)
DEFAULT_USE_PUSH = True

# serial and channel of a device whose call status became "ringing", by a push or a poll
SIGNAL_RING = f"{DOMAIN}_ring"
# serial of a device and whether a call push proved that its calls are pushed (CallStatusSensor)
SIGNAL_PUSH_CONFIRMED = f"{DOMAIN}_push_confirmed"
# serial of a device and whether a talk session from Home Assistant is open (camera.py); the
# device reports such a talk as a ring first (CallStatusSensor)
SIGNAL_TALK = f"{DOMAIN}_talk"
