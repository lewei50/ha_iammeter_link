"""Constants for the IAMMETER-Link integration."""

DOMAIN = "iammeter_link"
IAMMETER_API_URL = "http://open.iammeter.com/api/V1/sensor/UploadSensor"
IAMMETER_CLOUD_API_BASE_URL = "https://www.iammeter.com/api/v1"
IAMMETER_REGISTER_URL = (
    "https://www.iammeter.com/home/login?"
    "clientid=f466e14cf5474fcca6877d2c8a398263&register=1"
)
UPLOAD_VERSION = "HA_LINK1.01"

CONF_TOKEN = "token"
CONF_USERNAME = "username"
CONF_USER_ID = "user_id"
CONF_DEVICE_SN = "device_sn"
CONF_PLACE_ID = "place_id"
CONF_PLACE_NAME = "place_name"
CONF_PHASE_COUNT = "phase_count"

PHASES = (0, 1, 2)
PHASE_NAMES = {0: "A", 1: "B", 2: "C"}
PHASE_DATA_FIELDS = (
    "voltage",
    "current",
    "power",
    "import_energy",
    "export_energy",
)
PHASE_SOC_FIELD = "soc"

USE_TYPE_GRID = 1
USE_TYPE_INVERTER = 2
USE_TYPE_LOAD = 3
USE_TYPE_AC_STORAGE = 4
PHASE_USE_TYPES = {
    USE_TYPE_GRID: "Grid",
    USE_TYPE_INVERTER: "Inverter",
    USE_TYPE_LOAD: "Load",
    USE_TYPE_AC_STORAGE: "AC Storage",
}

UNUSED_SENSOR_VALUE = "0"

# Sensor fields for single-phase meter
SINGLE_PHASE_SENSORS = [
    "sensor_voltage",
    "sensor_current",
    "sensor_power",
    "sensor_import_energy",
    "sensor_export_energy",
]

# Sensor fields for three-phase meter
THREE_PHASE_SENSORS = {
    "A": [
        "sensor_voltage_a",
        "sensor_current_a",
        "sensor_power_a",
        "sensor_import_energy_a",
        "sensor_export_energy_a",
    ],
    "B": [
        "sensor_voltage_b",
        "sensor_current_b",
        "sensor_power_b",
        "sensor_import_energy_b",
        "sensor_export_energy_b",
    ],
    "C": [
        "sensor_voltage_c",
        "sensor_current_c",
        "sensor_power_c",
        "sensor_import_energy_c",
        "sensor_export_energy_c",
    ],
}

# Default sensors for single-phase meter
DEFAULT_SINGLE_PHASE_SENSORS = {
    "sensor_voltage": "sensor.wem3080_voltage",
    "sensor_current": "sensor.wem3080_current",
    "sensor_power": "sensor.wem3080_power",
    "sensor_import_energy": "sensor.wem3080_import_energy",
    "sensor_export_energy": "sensor.wem3080_export_energy",
}

# Default sensors for three-phase meter
DEFAULT_THREE_PHASE_SENSORS = {
    "A": {
        "sensor_voltage_a": "sensor.wem3080t_voltage_a",
        "sensor_current_a": "sensor.wem3080t_current_a",
        "sensor_power_a": "sensor.wem3080t_power_a",
        "sensor_import_energy_a": "sensor.wem3080t_import_energy_a",
        "sensor_export_energy_a": "sensor.wem3080t_export_energy_a",
    },
    "B": {
        "sensor_voltage_b": "sensor.wem3080t_voltage_b",
        "sensor_current_b": "sensor.wem3080t_current_b",
        "sensor_power_b": "sensor.wem3080t_power_b",
        "sensor_import_energy_b": "sensor.wem3080t_import_energy_b",
        "sensor_export_energy_b": "sensor.wem3080t_export_energy_b",
    },
    "C": {
        "sensor_voltage_c": "sensor.wem3080t_voltage_c",
        "sensor_current_c": "sensor.wem3080t_current_c",
        "sensor_power_c": "sensor.wem3080t_power_c",
        "sensor_import_energy_c": "sensor.wem3080t_import_energy_c",
        "sensor_export_energy_c": "sensor.wem3080t_export_energy_c",
    },
}
