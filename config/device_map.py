"""Device-to-subsystem mapping for FRC 4607, 2026 (second robot "Power Play").
CAN bus: "kachow"
Source: FRC4607/comp-bot2-2026 main branch (rework merged)

Signal keys in the exported wpilog follow the pattern:
    Phoenix6/TalonFX-{id}/{Signal}
    Phoenix6/CANcoder-{id}/{Signal}
    Phoenix6/Pigeon2-{id}/{Signal}

EXPECTED_DEVICES at the bottom of this file is the device manifest: every
device the robot should have on the bus.  A manifest device with no frames in
a log is reported as a fault, so keep it in step with the robot code.
"""

from dataclasses import dataclass
from typing import Dict, List, Tuple

# --- Swerve Drive (from TunerConstants.java) ---
SWERVE_MODULES = {
    "Front Left":  {"drive": 23, "steer": 22, "cancoder": 22},
    "Front Right": {"drive": 0,  "steer": 1,  "cancoder": 1},
    "Back Left":   {"drive": 2,  "steer": 3,  "cancoder": 3},
    "Back Right":  {"drive": 21, "steer": 20, "cancoder": 20},
}
SWERVE_DRIVE_GEAR_RATIO = 6.026785714285714
SWERVE_STEER_GEAR_RATIO = 26.09090909090909
SWERVE_COUPLE_RATIO = 3.857142857142857
SWERVE_WHEEL_RADIUS_INCHES = 1.973
SWERVE_SPEED_AT_12V = 5.12  # m/s
SWERVE_SLIP_CURRENT = 120.0  # A

# --- Intake Arm (IntakeArm.java) ---
INTAKE_ARM_MOTOR = 15
INTAKE_ARM_CANCODER = 15
INTAKE_ARM_SENSOR_TO_MECH = 2
INTAKE_ARM_ROTOR_TO_SENSOR = 23
INTAKE_ARM_MAX_AMPERAGE = 80

# --- Intake Wheels (IntakeWheels.java) ---
INTAKE_WHEELS_MOTOR = 14
INTAKE_WHEELS_MAX_AMPERAGE = 80

# --- Indexer (Indexer.java) ---
INDEXER_MOTOR = 13
INDEXER_MAX_AMPERAGE = 80

# --- Left Chamber (LeftChamber.java) ---
LEFT_CHAMBER_MOTOR = 6
LEFT_CHAMBER_MAX_AMPERAGE = 80

# --- Right Chamber (RightChamber.java) ---
RIGHT_CHAMBER_MOTOR = 17
RIGHT_CHAMBER_MAX_AMPERAGE = 80

# --- Left Turret (LeftTurret.java) ---
LEFT_TURRET_MOTOR = 7
LEFT_TURRET_ENCODER1 = 31
LEFT_TURRET_ENCODER2 = 32
LEFT_TURRET_ROTOR_TO_MECH = 10.2
LEFT_TURRET_MAX_AMPERAGE = 80

# --- Right Turret (RightTurret.java) ---
RIGHT_TURRET_MOTOR = 16
RIGHT_TURRET_ENCODER1 = 41
RIGHT_TURRET_ENCODER2 = 42
RIGHT_TURRET_ROTOR_TO_MECH = 10.2
RIGHT_TURRET_MAX_AMPERAGE = 80

# --- Left Hood (LeftHood.java) ---
LEFT_HOOD_MOTOR = 8
LEFT_HOOD_MAX_AMPERAGE = 80

# --- Right Hood (RightHood.java) ---
RIGHT_HOOD_MOTOR = 9
RIGHT_HOOD_MAX_AMPERAGE = 80

# --- Left Flywheel (LeftFlywheel.java) ---
LEFT_FLYWHEEL_MOTOR1 = 4
LEFT_FLYWHEEL_MOTOR2 = 5
LEFT_FLYWHEEL_MAX_AMPERAGE = 80

# --- Right Flywheel (RightFlywheel.java) ---
RIGHT_FLYWHEEL_MOTOR1 = 19
RIGHT_FLYWHEEL_MOTOR2 = 18
RIGHT_FLYWHEEL_MAX_AMPERAGE = 80

# --- IMU ---
PIGEON_ID = 0

# --- All TalonFX IDs (for power metrics) ---
ALL_TALON_IDS = set()
for _mod in SWERVE_MODULES.values():
    ALL_TALON_IDS.add(_mod["drive"])
    ALL_TALON_IDS.add(_mod["steer"])
for _id in [
    INTAKE_ARM_MOTOR, INTAKE_WHEELS_MOTOR, INDEXER_MOTOR,
    LEFT_CHAMBER_MOTOR, RIGHT_CHAMBER_MOTOR,
    LEFT_TURRET_MOTOR, RIGHT_TURRET_MOTOR,
    LEFT_HOOD_MOTOR, RIGHT_HOOD_MOTOR,
    LEFT_FLYWHEEL_MOTOR1, LEFT_FLYWHEEL_MOTOR2,
    RIGHT_FLYWHEEL_MOTOR1, RIGHT_FLYWHEEL_MOTOR2,
]:
    ALL_TALON_IDS.add(_id)

ALL_CANCODER_IDS = set()
for _mod in SWERVE_MODULES.values():
    ALL_CANCODER_IDS.add(_mod["cancoder"])
for _id in [
    INTAKE_ARM_CANCODER,
    LEFT_TURRET_ENCODER1, LEFT_TURRET_ENCODER2,
    RIGHT_TURRET_ENCODER1, RIGHT_TURRET_ENCODER2,
]:
    ALL_CANCODER_IDS.add(_id)


def talon_key(device_id: int, signal: str) -> str:
    """Build a Phoenix6 TalonFX signal key."""
    return f"Phoenix6/TalonFX-{device_id}/{signal}"


def cancoder_key(device_id: int, signal: str) -> str:
    """Build a Phoenix6 CANcoder signal key."""
    return f"Phoenix6/CANcoder-{device_id}/{signal}"


def pigeon_key(signal: str, device_id: int = PIGEON_ID) -> str:
    """Build a Phoenix6 Pigeon2 signal key."""
    return f"Phoenix6/Pigeon2-{device_id}/{signal}"


# ── Device manifest ──────────────────────────────────────────────────────────
# The hoods are TalonFXS controllers in the robot code.  The exact key prefix
# owlet writes for them has not been confirmed on a real log, so each device
# lists candidate log types and the first one found in a log is used.
TALONFXS_IDS = {LEFT_HOOD_MOTOR, RIGHT_HOOD_MOTOR}


@dataclass(frozen=True)
class Device:
    """One expected CAN device."""

    kind: str                    # "motor", "cancoder" or "pigeon"
    can_id: int
    name: str                    # short operator-facing name
    mechanism: str               # subsystem / metric group it belongs to
    log_types: Tuple[str, ...]   # candidate Phoenix6 key types, most likely first

    @property
    def prefixes(self) -> Tuple[str, ...]:
        return tuple(f"Phoenix6/{t}-{self.can_id}/" for t in self.log_types)

    @property
    def label(self) -> str:
        return f"{self.name} ({self.log_types[0]}-{self.can_id})"


def _motor(can_id: int, name: str, mechanism: str) -> Device:
    types = ("TalonFXS", "TalonFX") if can_id in TALONFXS_IDS else ("TalonFX",)
    return Device("motor", can_id, name, mechanism, types)


def _build_manifest() -> List[Device]:
    devices: List[Device] = []
    for mod_name, ids in SWERVE_MODULES.items():
        abbrev = "".join(w[0] for w in mod_name.split())
        devices.append(_motor(ids["drive"], f"{abbrev} Drive", "swerve"))
        devices.append(_motor(ids["steer"], f"{abbrev} Steer", "swerve"))
        devices.append(Device("cancoder", ids["cancoder"], f"{abbrev} Encoder", "swerve", ("CANcoder",)))
    devices += [
        _motor(INTAKE_ARM_MOTOR, "Intake Arm", "intake_arm"),
        Device("cancoder", INTAKE_ARM_CANCODER, "Intake Arm Encoder", "intake_arm", ("CANcoder",)),
        _motor(INTAKE_WHEELS_MOTOR, "Intake Wheels", "intake_wheels"),
        _motor(INDEXER_MOTOR, "Indexer", "indexer"),
        _motor(LEFT_CHAMBER_MOTOR, "L Chamber", "chamber"),
        _motor(RIGHT_CHAMBER_MOTOR, "R Chamber", "chamber"),
        _motor(LEFT_TURRET_MOTOR, "L Turret", "turret"),
        Device("cancoder", LEFT_TURRET_ENCODER1, "L Turret Enc 1", "turret", ("CANcoder",)),
        Device("cancoder", LEFT_TURRET_ENCODER2, "L Turret Enc 2", "turret", ("CANcoder",)),
        _motor(RIGHT_TURRET_MOTOR, "R Turret", "turret"),
        Device("cancoder", RIGHT_TURRET_ENCODER1, "R Turret Enc 1", "turret", ("CANcoder",)),
        Device("cancoder", RIGHT_TURRET_ENCODER2, "R Turret Enc 2", "turret", ("CANcoder",)),
        _motor(LEFT_HOOD_MOTOR, "L Hood", "hood"),
        _motor(RIGHT_HOOD_MOTOR, "R Hood", "hood"),
        _motor(LEFT_FLYWHEEL_MOTOR1, "L Fly1", "flywheel"),
        _motor(LEFT_FLYWHEEL_MOTOR2, "L Fly2", "flywheel"),
        _motor(RIGHT_FLYWHEEL_MOTOR1, "R Fly1", "flywheel"),
        _motor(RIGHT_FLYWHEEL_MOTOR2, "R Fly2", "flywheel"),
        Device("pigeon", PIGEON_ID, "Pigeon2 IMU", "imu", ("Pigeon2",)),
    ]
    return devices


EXPECTED_DEVICES: List[Device] = _build_manifest()
MOTOR_DEVICES: List[Device] = [d for d in EXPECTED_DEVICES if d.kind == "motor"]
MOTORS_BY_ID: Dict[int, Device] = {d.can_id: d for d in MOTOR_DEVICES}

# "TalonFX-23" / "CANcoder-22" / "Pigeon2-0" -> friendly name, for every
# candidate log type of every manifest device.
DEVICE_NAMES: Dict[str, str] = {
    f"{t}-{d.can_id}": d.name for d in EXPECTED_DEVICES for t in d.log_types
}


def device_name(device_tag: str) -> str:
    """Friendly name for a "TalonFX-23" style tag; the tag itself if unknown."""
    return DEVICE_NAMES.get(device_tag, device_tag)
