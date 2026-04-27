import sys
import threading
import time
import logging
import json
from typing import Optional, Dict, Any, List, Tuple

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QPushButton, QLabel, QLineEdit, QComboBox, QGroupBox, QFrame,
    QMessageBox, QInputDialog
)
from PyQt5.QtCore import QObject, QThread, pyqtSignal, Qt
from PyQt5.QtGui import QFont
import serial.tools.list_ports
# Import pystages components. If installation is successful, these are used.
# If installation failed, use the placeholder classes below.
try:
    from pystages.corvus import Corvus as CorvusEco, Vector
except ImportError:
    # --- PLACEHOLDER CLASSES TO ALLOW MOCK MODE WHEN PYSTAGES IS MISSING ---
    logger.critical("pystages library not found. Real controller mode is disabled. Use Mock GUI only.")
    class CorvusEco:
        def __init__(self, *args, **kwargs):
            raise NotImplementedError("Cannot use real controller: 'pystages' is missing.")
        def close(self): pass
        @property
        def position(self): return Vector(0,0,0)
        def calibrate(self): pass
        def calibrate_xy(self): pass
        def stop(self, axis: str): pass
        _velocity = 1.0
        @property
        def velocity(self): return self._velocity
        @velocity.setter
        def velocity(self, speed): self._velocity = speed

    class Vector:
        def __init__(self, x, y, z):
            self.x = x
            self.y = y
            self.z = z
    # ---------------------------------------------


# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# --- Controller Interfaces ---

class AbstractCorvusController:
    """Base interface defining required controller methods."""
    def __init__(self, name: str):
        self.name = name
        self.is_connected = False

    def connect(self) -> bool:
        raise NotImplementedError

    def disconnect(self):
        raise NotImplementedError

    def move_relative(self, axis: str, distance: float) -> bool:
        raise NotImplementedError

    def move_absolute(self, axis: str, position: float) -> bool:
        raise NotImplementedError

    def move_absolute_xyz(self, x: float, y: float, z: float) -> bool:
        """Moves all three axes simultaneously to absolute coordinates."""
        raise NotImplementedError

    def get_position(self, axis: str) -> Optional[float]:
        raise NotImplementedError

    def set_speed(self, axis: str, speed: float) -> bool:
        raise NotImplementedError

    def calibrate(self) -> bool:
        raise NotImplementedError

    def stop(self, axis: str) -> bool:
        raise NotImplementedError

class MockCorvusController(AbstractCorvusController):
    """Simulates a Corvus Eco controller for testing."""
    def __init__(self, name: str):
        super().__init__(name)
        self._positions = {'x': 0.0, 'y': 0.0, 'z': 0.0}
        self._speeds = {'x': 1.0, 'y': 1.0, 'z': 1.0}
        self._is_calibrated = False

    def connect(self) -> bool:
        self.is_connected = True
        logger.info(f"Mock controller {self.name} connected.")
        return True

    def disconnect(self):
        self.is_connected = False
        logger.info(f"Mock controller {self.name} disconnected.")

    def move_relative(self, axis: str, distance: float) -> bool:
        if not self.is_connected or axis not in self._positions:
            return False

        # Simulate movement time based on speed
        time.sleep(abs(distance) / self._speeds[axis] * 0.01)

        self._positions[axis] += distance
        logger.info(f"Mock {axis.upper()} moved relative by {distance}. New position: {self._positions[axis]}")
        return True

    def move_absolute(self, axis: str, position: float) -> bool:
        if not self.is_connected or axis not in self._positions:
            return False

        distance = position - self._positions[axis]
        time.sleep(abs(distance) / self._speeds[axis] * 0.01)

        self._positions[axis] = position
        logger.info(f"Mock {axis.upper()} moved absolute to {position}.")
        return True

    def move_absolute_xyz(self, x: float, y: float, z: float) -> bool:
        """Simulate simultaneous absolute movement for X, Y, Z."""
        if not self.is_connected:
            return False

        # In a mock, we calculate the max movement time to simulate
        # simultaneous arrival (simplified)
        x_dist = abs(x - self._positions['x'])
        y_dist = abs(y - self._positions['y'])
        z_dist = abs(z - self._positions['z'])

        max_time_factor = max(x_dist / self._speeds['x'], y_dist / self._speeds['y'], z_dist / self._speeds['z']) if max(self._speeds.values()) > 0 else 0
        time.sleep(max_time_factor * 0.01)

        self._positions['x'] = x
        self._positions['y'] = y
        self._positions['z'] = z
        logger.info(f"Mock moved absolute XYZ to: {x}, {y}, {z}")
        return True

    def get_position(self, axis: str) -> Optional[float]:
        if not self.is_connected or axis not in self._positions:
            return None
        return round(self._positions[axis], 4)

    def set_speed(self, axis: str, speed: float) -> bool:
        """
        Simulate setting movement speed. Matches real hardware by applying
        the speed *globally* to all axes, regardless of the input 'axis'.
        """
        if not self.is_connected:
            return False

        # Apply speed to all stored axes to simulate a global velocity setting
        for a in self._speeds:
            self._speeds[a] = speed

        logger.info(f"Mock set ALL axes speed to {speed} mm/s (triggered by {axis.upper()} input)")
        return True

    def calibrate(self) -> bool:
        if not self.is_connected:
            return False
        logger.info("Mock calibration started...")
        time.sleep(1.5) # Simulate calibration time
        self._positions = {'x': 0.0, 'y': 0.0, 'z': 0.0}
        self._is_calibrated = True
        logger.info("Mock calibration finished. Position reset to (0, 0, 0).")
        return True

    def stop(self, axis: str) -> bool:
        if not self.is_connected:
            return False
        logger.info(f"Mock stop command issued for {axis.upper()}.")
        # In a mock, stopping primarily prevents further motion commands.
        return True


class CorvusController(AbstractCorvusController):
    """Wrapper for the physical Corvus Eco controller."""
    def __init__(self, name: str, port: str):
        super().__init__(name)
        self.port = port
        self.controller: Optional[CorvusEco] = None # The pystages object

    def connect(self) -> bool:
        """Establish connection to the Corvus controller"""
        if 'CorvusEco' not in globals() or CorvusEco == CorvusController:
            logger.critical(f"Connection to {self.name} FAILED. 'pystages' library is missing.")
            self.is_connected = False
            return False

        try:
            logger.info(f"Connecting to {self.name} on {self.port}")
            # Ensure the placeholder is not being used
            if 'pystages' in sys.modules:
                self.controller = CorvusEco(dev=self.port, serial_number=None)
                self.is_connected = True
                logger.info(f"Successfully connected to {self.name}")
                return True
            else:
                 raise ImportError("pystages not available for real connection.")

        except Exception as e:
            logger.error(f"Failed to connect to {self.name}: {e}")
            self.is_connected = False
            return False

    def disconnect(self):
        if self.controller:
            self.controller.close()
        self.controller = None
        self.is_connected = False
        logger.info(f"{self.name} disconnected.")

    def move_relative(self, axis: str, distance: float) -> bool:
        if not self.is_connected or not self.controller: return False
        try:
            vector_kwargs = {axis: distance}
            self.controller.move_relative(Vector(**vector_kwargs))
            logger.info(f"{self.name}: Moved {axis.upper()} relative by {distance}")
            return True
        except Exception as e:
            logger.error(f"Failed to move {axis.upper()} on {self.name}: {e}")
            return False

    def move_absolute(self, axis: str, position: float) -> bool:
        if not self.is_connected or not self.controller: return False
        try:
            # CorvusEco.move_absolute takes a Vector
            current_pos = self.controller.position.to_dict()
            current_pos[axis] = position
            self.controller.move_absolute(Vector(**current_pos))
            logger.info(f"{self.name}: Moved {axis.upper()} absolute to {position}")
            return True
        except Exception as e:
            logger.error(f"Failed to move {axis.upper()} absolute on {self.name}: {e}")
            return False

    def move_absolute_xyz(self, x: float, y: float, z: float) -> bool:
        """Moves all three axes simultaneously to absolute coordinates."""
        if not self.is_connected or not self.controller: return False
        try:
            self.controller.move_absolute(Vector(x=x, y=y, z=z))
            logger.info(f"{self.name}: Moved absolute XYZ to: {x}, {y}, {z}")
            return True
        except Exception as e:
            logger.error(f"Failed to move absolute XYZ on {self.name}: {e}")
            return False


    def get_position(self, axis: str) -> Optional[float]:
        if not self.is_connected or not self.controller: return None
        try:
            pos = self.controller.position
            if axis == 'x': return pos.x
            if axis == 'y': return pos.y
            if axis == 'z': return pos.z
            return None
        except Exception as e:
            logger.warning(f"Failed to get position for {axis.upper()} on {self.name}: {e}")
            return None

    def set_speed(self, axis: str, speed: float) -> bool:
        """Set movement speed for axis (affects ALL axes globally)."""
        if not self.is_connected or not self.controller:
            return False
        try:
            # Corvus Eco controllers typically have a single global velocity setting.
            self.controller.velocity = speed
            logger.info(f"{self.name}: Set global velocity to {speed} mm/s")
            return True
        except Exception as e:
            logger.error(f"Failed to set global speed on {self.name}: {e}")
            return False

    def calibrate(self) -> bool:
        if not self.is_connected or not self.controller: return False
        try:
            self.controller.calibrate()
            logger.info(f"{self.name}: Calibration finished.")
            return True
        except Exception as e:
            logger.error(f"Failed to calibrate on {self.name}: {e}")
            return False

    def stop(self, axis: str) -> bool:
        if not self.is_connected or not self.controller: return False
        try:
            self.controller.stop(axis)
            logger.info(f"{self.name}: Stop command issued for {axis.upper()}.")
            return True
        except Exception as e:
            logger.error(f"Failed to stop {axis.upper()} on {self.name}: {e}")
            return False


# --- Worker for Position Monitoring ---
class PositionMonitorWorker(QObject):
    """
    Worker object for continuous position monitoring in a separate thread.
    Uses signals to safely communicate with the main GUI thread.
    """
    positions_updated = pyqtSignal(dict)
    finished = pyqtSignal()

    def __init__(self, controller: AbstractCorvusController, parent=None):
        super().__init__(parent)
        self.controller = controller
        self._running = True

    def stop(self):
        """Request the thread to stop its loop."""
        self._running = False

    def run(self):
        """The main loop for the worker thread."""
        while self._running and self.controller.is_connected:
            try:
                positions = {}
                for axis in ['x', 'y', 'z']:
                    position = self.controller.get_position(axis)
                    if position is not None:
                        positions[axis] = position

                if positions:
                    self.positions_updated.emit(positions)

            except Exception as e:
                # Log error but keep running if possible
                logger.error(f"Error reading position: {e}")

            time.sleep(0.5) # Poll every 500ms

        self.finished.emit()

# --- GUI Components ---

class MotorControlPanel(QGroupBox):
    """Widget group for controlling a single motor axis."""
    def __init__(self, axis: str, controller: AbstractCorvusController, parent=None):
        super().__init__(f"{axis.upper()} Axis Control", parent)
        self.axis = axis
        self.controller = controller
        self.setTitle(f"{axis.upper()} Axis Control")
        self.layout = QVBoxLayout(self)
        self.setStyleSheet("QGroupBox { font-weight: bold; }")
        self.setup_ui()

    def setup_ui(self):
        # 1. Position Display
        pos_layout = QHBoxLayout()
        pos_layout.addWidget(QLabel(f"{self.axis.upper()} Position (mm):"))
        self.position_label = QLabel("0.0000")
        self.position_label.setFont(QFont("Arial", 12, QFont.Bold))
        self.position_label.setStyleSheet("color: darkblue;")
        pos_layout.addWidget(self.position_label)
        self.layout.addLayout(pos_layout)

        # 2. Relative Movement
        rel_group = QGroupBox("Relative Move")
        rel_layout = QGridLayout(rel_group)
        self.step_size_input = QLineEdit("1.0")
        self.step_size_input.setValidator(self.float_validator())
        self.step_size_input.setFixedWidth(60)

        btn_minus = QPushButton(f"- Step ({self.axis.upper()})")
        btn_minus.clicked.connect(lambda: self.move_relative(-self.get_step_size()))
        btn_plus = QPushButton(f"+ Step ({self.axis.upper()})")
        btn_plus.clicked.connect(lambda: self.move_relative(self.get_step_size()))

        rel_layout.addWidget(QLabel("Step Size (mm):"), 0, 0)
        rel_layout.addWidget(self.step_size_input, 0, 1)
        rel_layout.addWidget(btn_minus, 1, 0)
        rel_layout.addWidget(btn_plus, 1, 1)
        self.layout.addWidget(rel_group)

        # 3. Absolute Movement
        abs_group = QGroupBox("Absolute Move")
        abs_layout = QHBoxLayout(abs_group)
        self.abs_pos_input = QLineEdit("0.0")
        self.abs_pos_input.setValidator(self.float_validator())
        btn_abs = QPushButton(f"Go to {self.axis.upper()}")
        btn_abs.clicked.connect(self.move_absolute)
        abs_layout.addWidget(self.abs_pos_input)
        abs_layout.addWidget(btn_abs)
        self.layout.addWidget(abs_group)

        # 4. Speed Setting
        speed_group = QGroupBox("Speed (Global)")
        speed_layout = QHBoxLayout(speed_group)
        self.speed_input = QLineEdit("1.0")
        self.speed_input.setValidator(self.float_validator())
        btn_speed = QPushButton("Set Speed")
        btn_speed.clicked.connect(self.set_speed)
        speed_layout.addWidget(self.speed_input)
        speed_layout.addWidget(btn_speed)
        self.layout.addWidget(speed_group)

        # 5. Stop Button
        btn_stop = QPushButton(f"STOP {self.axis.upper()}")
        btn_stop.setStyleSheet("background-color: red; color: white; font-weight: bold;")
        btn_stop.clicked.connect(self.stop)
        self.layout.addWidget(btn_stop)

        self.layout.addStretch(1)

    def float_validator(self):
        from PyQt5.QtGui import QDoubleValidator
        return QDoubleValidator(-1000.0, 1000.0, 4)

    def get_step_size(self) -> float:
        try:
            return float(self.step_size_input.text())
        except ValueError:
            return 1.0

    def move_relative(self, distance: float):
        threading.Thread(target=lambda: self.controller.move_relative(self.axis, distance)).start()

    def move_absolute(self):
        try:
            position = float(self.abs_pos_input.text())
            threading.Thread(target=lambda: self.controller.move_absolute(self.axis, position)).start()
        except ValueError:
            QMessageBox.warning(self, "Input Error", "Please enter a valid number for absolute position.")

    def set_speed(self):
        try:
            speed = float(self.speed_input.text())
            threading.Thread(target=lambda: self.controller.set_speed(self.axis, speed)).start()
        except ValueError:
            QMessageBox.warning(self, "Input Error", "Please enter a valid number for speed.")

    def stop(self):
        threading.Thread(target=lambda: self.controller.stop(self.axis)).start()

    def update_position(self, position: float):
        self.position_label.setText(f"{position:.4f}")


class ControllerGUI(QMainWindow):
    """Main window for controlling a single Corvus Eco instance."""

    # Store presets in a static/class variable or file-based storage
    # For simplicity, we'll use a simple file-based JSON storage here.
    PRESET_FILE = "corvus_presets.json"

    def __init__(self, controller: AbstractCorvusController, disconnection_callback, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.disconnection_callback = disconnection_callback
        self.setWindowTitle(f"Corvus Eco Controller: {controller.name}")
        self.setGeometry(100, 100, 800, 600)

        # Load presets (Position, Name)
        self.presets: List[Tuple[Optional[Dict[str, float]], Optional[str]]] = self._load_presets()

        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.main_layout = QVBoxLayout(self.central_widget)

        self.setup_ui()

        # Start monitoring thread
        self.thread = QThread()
        self.worker = PositionMonitorWorker(self.controller)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.positions_updated.connect(self.update_motor_positions)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)
        self.thread.start()

    def _load_presets(self) -> List[Tuple[Optional[Dict[str, float]], Optional[str]]]:
        """Loads presets from the JSON file."""
        try:
            with open(self.PRESET_FILE, 'r') as f:
                data = json.load(f)
                # Ensure the loaded data is 10 slots long
                if isinstance(data, list) and len(data) == 10:
                    # Convert list of dicts/None back to list of tuples
                    return [(p if p is not None else (None, None)) for p in data]
        except FileNotFoundError:
            logger.info("Presets file not found. Creating default presets.")
        except json.JSONDecodeError:
            logger.error("Error decoding presets file. Using default presets.")

        # Default: 10 empty slots
        return [(None, None) for _ in range(10)]

    def _save_presets(self):
        """Saves presets to the JSON file."""
        try:
            # Convert list of tuples to list of dicts/None for JSON serialization
            data = [p if p[0] is not None else None for p in self.presets]
            with open(self.PRESET_FILE, 'w') as f:
                json.dump(data, f, indent=4)
        except Exception as e:
            logger.error(f"Failed to save presets: {e}")

    def setup_ui(self):
        # 1. Title and Status
        title_label = QLabel(f"Connected to: {self.controller.name}")
        title_label.setFont(QFont("Arial", 16, QFont.Bold))
        self.main_layout.addWidget(title_label)

        # 2. Motor Control Panels
        self.motor_panels = {}
        panel_container = QHBoxLayout()
        for axis in ['x', 'y', 'z']:
            panel = MotorControlPanel(axis, self.controller)
            self.motor_panels[axis] = panel
            panel_container.addWidget(panel)
        self.main_layout.addLayout(panel_container)

        # 3. Global Controls (Calibration, Stop All)
        global_controls = QGroupBox("Global Operations")
        global_layout = QHBoxLayout(global_controls)

        btn_calibrate = QPushButton("Calibrate All (Set 0,0,0)")
        btn_calibrate.clicked.connect(self.calibrate)

        btn_stop_all = QPushButton("STOP ALL MOTORS")
        btn_stop_all.setStyleSheet("background-color: darkred; color: white; font-weight: bold;")
        btn_stop_all.clicked.connect(self.stop_all)

        global_layout.addWidget(btn_calibrate)
        global_layout.addWidget(btn_stop_all)
        self.main_layout.addWidget(global_controls)

        # 4. XYZ Coordinate Input and Preset Management
        input_group = QGroupBox("Direct XYZ Movement & Presets")
        input_layout = QVBoxLayout(input_group)

        # XYZ Coordinate Input
        coord_layout = QHBoxLayout()
        coord_layout.addWidget(QLabel("XYZ Coords (x y z):"))
        self.coord_input = QLineEdit()
        self.coord_input.setPlaceholderText("e.g., 60.321 20.156 10.548")
        self.coord_input.returnPressed.connect(self.move_to_coords)

        btn_move_coords = QPushButton("Move (Enter)")
        btn_move_coords.clicked.connect(self.move_to_coords)

        coord_layout.addWidget(self.coord_input)
        coord_layout.addWidget(btn_move_coords)
        input_layout.addLayout(coord_layout)

        # Preset Management
        preset_layout = QHBoxLayout()
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumWidth(250)
        self.update_preset_combo()

        btn_save_preset = QPushButton("Save Current Position")
        btn_save_preset.clicked.connect(self.save_current_position_dialog)

        btn_go_preset = QPushButton("Go to Preset")
        btn_go_preset.clicked.connect(self.move_to_preset)

        preset_layout.addWidget(self.preset_combo)
        preset_layout.addWidget(btn_save_preset)
        preset_layout.addWidget(btn_go_preset)
        input_layout.addLayout(preset_layout)

        self.main_layout.addWidget(input_group)
        self.main_layout.addStretch(1)

    def update_motor_positions(self, positions: Dict[str, float]):
        """Updates the position labels in the GUI."""
        for axis, position in positions.items():
            if axis in self.motor_panels:
                self.motor_panels[axis].update_position(position)

    def calibrate(self):
        reply = QMessageBox.question(self, 'Calibration',
            "Calibration will reset the current position to (0, 0, 0) and home the stage. Are you sure?",
            QMessageBox.Yes | QMessageBox.No)

        if reply == QMessageBox.Yes:
            threading.Thread(target=self.controller.calibrate).start()

    def stop_all(self):
        threading.Thread(target=lambda: [self.controller.stop(a) for a in ['x', 'y', 'z']]).start()

    def move_to_coords(self):
        """Parses the input bar and commands an absolute move."""
        text = self.coord_input.text().strip()
        parts = text.split()

        if len(parts) != 3:
            QMessageBox.warning(self, "Input Error", "Please enter exactly three space-separated coordinates (x y z).")
            return

        try:
            x = float(parts[0])
            y = float(parts[1])
            z = float(parts[2])
        except ValueError:
            QMessageBox.warning(self, "Input Error", "Coordinates must be valid numbers.")
            return

        threading.Thread(target=lambda: self.controller.move_absolute_xyz(x, y, z)).start()

    def save_current_position_dialog(self):
        """Gets a name for the preset and saves the current position."""
        current_x = self.controller.get_position('x')
        current_y = self.controller.get_position('y')
        current_z = self.controller.get_position('z')

        if any(p is None for p in [current_x, current_y, current_z]):
            QMessageBox.critical(self, "Error", "Cannot read current position. Ensure controller is connected and functional.")
            return

        # Get name from user
        name, ok = QInputDialog.getText(self, 'Save Coordinate Preset',
            f'Enter a name for the coordinate: ({current_x:.3f}, {current_y:.3f}, {current_z:.3f})')

        if ok and name:
            self._save_current_position(name, current_x, current_y, current_z)

    def _save_current_position(self, name: str, x: float, y: float, z: float):
        """Saves the position to the selected slot."""
        idx = self.preset_combo.currentIndex()

        position_data = {'x': round(x, 4), 'y': round(y, 4), 'z': round(z, 4)}
        self.presets[idx] = (position_data, name)

        self.update_preset_combo()
        self._save_presets()
        QMessageBox.information(self, "Preset Saved", f"Position '{name}' saved to Slot {idx + 1}.")

    def update_preset_combo(self):
        """Refreshes the dropdown menu items."""
        self.preset_combo.clear()
        for i, (pos_data, name) in enumerate(self.presets):
            slot_name = f"Slot {i+1}: "
            if pos_data is not None:
                coords = f"({pos_data['x']:.3f}, {pos_data['y']:.3f}, {pos_data['z']:.3f})"
                slot_name += f"{name} {coords}"
            else:
                slot_name += "<Empty>"
            self.preset_combo.addItem(slot_name)

    def move_to_preset(self):
        """Triggers movement to the selected preset coordinates."""
        idx = self.preset_combo.currentIndex()
        pos_data, name = self.presets[idx]

        if pos_data is None:
            QMessageBox.warning(self, "Preset Error", f"Slot {idx + 1} is empty. Save a position first.")
            return

        x = pos_data['x']
        y = pos_data['y']
        z = pos_data['z']

        # Display coordinates in the input bar before moving
        self.coord_input.setText(f"{x:.3f} {y:.3f} {z:.3f}")

        reply = QMessageBox.question(self, 'Move to Preset',
            f"Move to preset '{name}' at ({x:.3f}, {y:.3f}, {z:.3f})?",
            QMessageBox.Yes | QMessageBox.No)

        if reply == QMessageBox.Yes:
            threading.Thread(target=lambda: self.controller.move_absolute_xyz(x, y, z)).start()

    def closeEvent(self, event):
        """Handle window closing gracefully."""
        self.worker.stop()
        self.thread.wait() # Wait for the thread to finish
        self.controller.disconnect()
        self.disconnection_callback(self.controller.name)
        event.accept()


class MainGUI(QMainWindow):
    """Main startup window for Corvus Eco application."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Corvus Eco Dual Controller Setup")
        self.setGeometry(100, 100, 500, 300)

        self.controllers: Dict[str, AbstractCorvusController] = {}
        self.controller_guis: Dict[str, ControllerGUI] = {}

        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.main_layout = QVBoxLayout(self.central_widget)

        self.setup_ui()
        self.refresh_ports()

    def setup_ui(self):
        # Header
        header_label = QLabel("Corvus Eco Motor Stage Control")
        header_label.setFont(QFont("Arial", 14, QFont.Bold))
        self.main_layout.addWidget(header_label, alignment=Qt.AlignCenter)

        # Controller 1 Setup
        self.controller_group_1 = self._create_controller_group("Controller 1", 0)
        self.main_layout.addWidget(self.controller_group_1)

        # Controller 2 Setup
        self.controller_group_2 = self._create_controller_group("Controller 2", 1)
        self.main_layout.addWidget(self.controller_group_2)

        # General Buttons
        general_layout = QHBoxLayout()
        btn_refresh = QPushButton("Refresh Ports")
        btn_refresh.clicked.connect(self.refresh_ports)

        btn_mock_1 = QPushButton("Open Mock GUI (Controller 1)")
        btn_mock_1.clicked.connect(lambda: self.open_mock_gui("Controller 1"))

        btn_mock_2 = QPushButton("Open Mock GUI (Controller 2)")
        btn_mock_2.clicked.connect(lambda: self.open_mock_gui("Controller 2"))

        general_layout.addWidget(btn_refresh)
        general_layout.addWidget(btn_mock_1)
        general_layout.addWidget(btn_mock_2)

        self.main_layout.addLayout(general_layout)
        self.main_layout.addStretch(1)

    def _create_controller_group(self, name: str, index: int) -> QGroupBox:
        group = QGroupBox(name)
        layout = QGridLayout(group)

        # Port Selection
        port_combo_name = f'port_combo_{index}'
        setattr(self, port_combo_name, QComboBox())
        port_combo = getattr(self, port_combo_name)

        # Status Label
        status_label_name = f'status_label_{index}'
        setattr(self, status_label_name, QLabel("Disconnected"))
        status_label = getattr(self, status_label_name)
        status_label.setStyleSheet("color: red;")

        # Connect Button
        btn_connect = QPushButton("Connect & Open GUI")
        btn_connect.clicked.connect(lambda: self.connect_controller(name))

        layout.addWidget(QLabel("COM Port:"), 0, 0)
        layout.addWidget(port_combo, 0, 1)
        layout.addWidget(QLabel("Status:"), 1, 0)
        layout.addWidget(status_label, 1, 1)
        layout.addWidget(btn_connect, 0, 2, 2, 1)

        return group

    def refresh_ports(self):
        """Populates the COM port dropdowns."""
        ports = serial.tools.list_ports.comports()
        port_list = [port.device for port in ports]

        for index in [0, 1]:
            combo = getattr(self, f'port_combo_{index}')
            combo.clear()
            if port_list:
                combo.addItems(port_list)
            else:
                combo.addItem("No COM ports found")

    def connect_controller(self, name: str):
        """Attempts to connect to the physical controller."""
        if name in self.controllers:
            QMessageBox.warning(self, "Warning", f"{name} is already connected or its GUI is open.")
            return

        index = 0 if name == "Controller 1" else 1
        port_combo = getattr(self, f'port_combo_{index}')
        port = port_combo.currentText()

        if port == "No COM ports found" or not port:
            QMessageBox.critical(self, "Error", f"No port selected for {name}.")
            return

        controller = CorvusController(name=name, port=port)
        if controller.connect():
            self._handle_successful_connection(name, controller)
        else:
            QMessageBox.critical(self, "Error", f"Failed to connect to {name} on {port}.")

    def open_mock_gui(self, name: str):
        """Opens the GUI using a simulated controller."""
        if name in self.controllers:
            QMessageBox.warning(self, "Warning", f"{name} is already connected or its GUI is open.")
            return

        controller = MockCorvusController(name=name)
        if controller.connect():
            self._handle_successful_connection(name, controller)
        else:
            QMessageBox.critical(self, "Error", f"Failed to create mock controller for {name}.")

    def _handle_successful_connection(self, name: str, controller: AbstractCorvusController):
        self.controllers[name] = controller
        index = 0 if name == "Controller 1" else 1
        status_label = getattr(self, f'status_label_{index}')
        status_label.setText("Connected" if isinstance(controller, CorvusController) else "Mock Connected")
        status_label.setStyleSheet("color: green;")

        gui = ControllerGUI(controller, self.controller_disconnected)
        gui.show()
        self.controller_guis[name] = gui

        QMessageBox.information(self, "Success", f"{name} {type(controller).__name__} started successfully!")

    def controller_disconnected(self, name: str):
        """Called when a controller is disconnected"""
        if name in self.controllers:
            del self.controllers[name]
        if name in self.controller_guis:
            del self.controller_guis[name]

        index = 0 if name == "Controller 1" else 1
        status_label = getattr(self, f'status_label_{index}')
        status_label.setText("Disconnected")
        status_label.setStyleSheet("color: red;")


def main():
    """Main application entry point"""
    app = QApplication(sys.argv)
    try:
        main_gui = MainGUI()
        main_gui.show()
        sys.exit(app.exec_())
    except Exception as e:
        QMessageBox.critical(None, "Fatal Error", f"Application failed to start: {e}")
        logger.error(f"Application error: {e}")
        sys.exit(1)

if __name__ == '__main__':
    main()
