"""
sentech.py - OMRON SENTECH camera: change settings, take images.

    from sentech import Camera
    cam = Camera()
    cam.exposure(2500)            # microseconds
    cam.gain(90)                  # camera units
    cam.trigger("Software")       # "Software", "Off" (free run) or a camera input such as "Line0"
    image = cam.grab()            # numpy image, BGR (as OpenCV uses), or None

Settings return True or False, grab() returns an image or None. Nothing raises,
so a camera problem cannot crash the main program:

    if image is None:
        print(cam.error)          # also logged as a warning

The camera opens on first use. If it is lost, the next call reopens it and restores all settings.
Needs numpy and stapipy (stapipy comes with SentechSDK).
"""
import logging
import threading
import time

import numpy as np

try:
    import stapipy as st
except ImportError as e:
    st, _import_error = None, e

# ------------------------------- CONFIG -------------------------------
SERIAL      = ""            # as printed on the camera, "" = first camera found

EXPOSURE_US = 2500
GAIN        = 90            # camera units, not dB
TRIGGER     = "Software"    # "Software", "Off" (free run) or a camera input such as "Line0"

ROI         = None          # None = leave as is, or (x, y, width, height)
REVERSE_X   = False
REVERSE_Y   = False

TIMEOUT_MS  = 600           # wait for one image, must be longer than the exposure
TRIES       = 3             # software trigger only: triggers before giving up
REOPEN_S    = 5             # after a failed open, wait this long before trying again
# ----------------------------------------------------------------------

log = logging.getLogger("sentech")


class CameraError(Exception):
    """Used inside this file only."""


class Camera:
    _system = None                      # the SDK allows one system, shared by all cameras
    _system_lock = threading.Lock()

    def __init__(self, serial=SERIAL):
        self.serial = serial
        self.error = ""                 # why the last call failed, "" = it worked
        self._device = None
        self._stream = None
        self._converter = None
        self._running = False
        self._retry_at = 0.0
        self._open_error = ""
        self._lock = threading.RLock()
        self._settings = {}             # everything to restore after a reopen
        self._settings.update(self._exposure_nodes(EXPOSURE_US))
        self._settings.update(self._gain_nodes(GAIN))
        self._settings.update(self._trigger_nodes(TRIGGER))
        self._settings.update({"ReverseX": REVERSE_X, "ReverseY": REVERSE_Y})
        if ROI is not None:
            self._settings.update(self._roi_nodes(*ROI))

    # ------------------------------ settings ------------------------------
    def exposure(self, microseconds):
        return self._apply(self._exposure_nodes(microseconds))

    def gain(self, value):
        return self._apply(self._gain_nodes(value))

    def trigger(self, source):
        return self._apply(self._trigger_nodes(source))

    def roi(self, x, y, width, height):
        return self._apply(self._roi_nodes(x, y, width, height))

    def set(self, name, value):
        """Any other camera setting by its name in StViewer, e.g. set("Gamma", 1)."""
        return self._apply({name: value})

    def get(self, name):
        """Read any camera setting back. None if it failed."""
        return self._safely(lambda: self._read(name))

    # ------------------------------- images -------------------------------
    def grab(self, timeout_ms=TIMEOUT_MS):
        """Software: trigger and return that image. Off: return a new image.
        Camera input: return the oldest waiting image, or wait for the next one."""
        return self._safely(lambda: self._grab(timeout_ms))

    def flush(self):
        """Throw away waiting images. Use before arming a camera input trigger."""
        return self._safely(self._drain) is not None

    # ----------------------------- open, close ----------------------------
    def open(self):
        """Optional: every call opens the camera when needed."""
        return self._safely(lambda: True) is True

    def close(self):
        with self._lock:
            self._close()

    # ================================ inside ================================
    @staticmethod
    def _exposure_nodes(us):
        return {"ExposureMode": "Timed", "ExposureAuto": "Off", "ExposureTime": us}

    @staticmethod
    def _gain_nodes(value):
        return {"GainAuto": "Off", "Gain": value}

    @staticmethod
    def _trigger_nodes(source):
        if source == "Off":
            return {"TriggerMode": "Off"}
        # Mode first: the camera locks TriggerSource while TriggerMode is Off.
        return {"TriggerSelector": "FrameStart", "TriggerMode": "On", "TriggerSource": source}

    @staticmethod
    def _roi_nodes(x, y, width, height):
        # Offsets go to 0 first, otherwise a bigger size may not fit. See _write_all.
        return {"Width": width, "Height": height, "OffsetX": x, "OffsetY": y}

    # Not every model has these. If one is missing, it is already the same as this value.
    _OPTIONAL = {"ExposureMode": "Timed", "ExposureAuto": "Off", "GainAuto": "Off",
                 "TriggerSelector": "FrameStart", "ReverseX": False, "ReverseY": False}
    _OLD_NAMES = {"Gain": "GainRaw", "ExposureTime": "ExposureTimeRaw"}

    def _safely(self, work):
        """Open if needed and run. Any problem becomes self.error and None."""
        with self._lock:
            try:
                self._open()
                result = work()
                self.error = ""
                return result
            except Exception as e:          # SDK errors included
                self.error = "camera %s: %s" % (self.serial or "(first found)", e)
                log.warning(self.error)
                if self._is_lost():
                    self._close()           # reopened by the next call
                return None

    def _apply(self, nodes):
        def work():
            try:
                self._write_all(nodes)
            except Exception:               # put back what a half-done change touched
                if not self._is_lost():
                    self._write_all({n: self._settings[n] for n in nodes if n in self._settings})
                raise
            self._settings.update(nodes)    # only settings that worked are restored later
            return True
        return self._safely(work) is True

    # ------------------------------ open, close ------------------------------
    def _open(self):
        if self._device is not None:
            return
        if st is None:
            raise CameraError("stapipy is not installed (%s)" % _import_error)
        if time.monotonic() < self._retry_at:
            raise CameraError("not connected (%s)" % self._open_error)
        try:
            self._device = self._find()
            self._write_all(self._settings)
            self._stream = self._device.create_datastream()
            self._converter = st.create_converter(st.EStConverterType.PixelFormat)
            self._converter.destination_pixel_format = st.EStPixelFormatNamingConvention.BGR8
            self._start()
        except Exception as e:
            self._close()
            self._open_error = str(e)
            self._retry_at = time.monotonic() + REOPEN_S
            raise

    def _find(self):
        with Camera._system_lock:
            cameras = _scan()
            for interface, index, serial, _ in cameras:
                if self.serial in ("", serial):
                    return interface.create_device_by_index(index)
        raise CameraError("not found. Cameras seen: %s" % (", ".join(c[2] for c in cameras) or "none"))

    def _close(self, answering=True):
        try:
            if self._device is not None and answering and not self._is_lost():
                self._stop()                # talking to a dead camera would block for seconds
                self._write("TriggerMode", "Off")
            elif self._running:
                self._stream.stop_acquisition()
        except Exception as e:
            log.debug("close: %s", e)
        self._running = False
        self._converter = self._stream = self._device = None

    def _is_lost(self):
        try:
            return self._device is not None and bool(self._device.is_device_lost)
        except Exception:
            return True

    def _start(self):
        self._stream.start_acquisition()
        self._device.acquisition_start()
        self._running = True

    def _stop(self):
        if self._running:
            self._running = False
            self._device.acquisition_stop()
            self._stream.stop_acquisition()

    # ----------------------------- camera nodes -----------------------------
    def _node(self, name):
        nodemap = self._device.remote_port.nodemap
        node = nodemap.get_node(name)
        if node is None and name in self._OLD_NAMES:
            node = nodemap.get_node(self._OLD_NAMES[name])
        if node is None:
            raise CameraError("this camera has no setting %s" % name)
        return node

    def _write_all(self, nodes):
        was_running = self._running
        try:
            if "Width" in nodes and "OffsetX" in nodes:
                self._stop()
                self._write("OffsetX", 0)
                self._write("OffsetY", 0)
            for name, value in nodes.items():
                optional = name in self._OPTIONAL and self._OPTIONAL[name] == value
                try:
                    self._write(name, value, may_stop=not optional)
                except CameraError:
                    if not optional:
                        raise
        finally:
            if was_running and not self._running:
                self._start()

    def _write(self, name, value, may_stop=True):
        node = self._node(name)
        if not node.is_writable:
            if may_stop:
                self._stop()                # some settings are locked while images are running
            if not node.is_writable:
                raise CameraError("%s cannot be changed now" % name)
        kind, types = node.principal_interface_type, st.EGCInterfaceType
        if kind in (types.IFloat, types.IInteger):
            if kind == types.IFloat:
                number, value = st.PyIFloat(node), float(value)
            else:
                number, value = st.PyIInteger(node), int(value)
            if not number.min <= value <= number.max:
                raise CameraError("%s must be %g-%g, got %g" % (name, number.min, number.max, value))
            number.value = value
        elif kind == types.IBoolean:
            st.PyIBoolean(node).value = bool(value)
        elif kind == types.IEnumeration:
            choices = st.PyIEnumeration(node)
            try:
                entry = st.PyIEnumEntry(choices[str(value)])
            except Exception:
                raise CameraError("%s has no choice %r" % (name, value)) from None
            choices.set_entry_value(entry)
        else:
            raise CameraError("%s cannot be set" % name)

    def _read(self, name):
        node, types = self._node(name), st.EGCInterfaceType
        if node.principal_interface_type == types.IEnumeration:
            return st.PyIEnumEntry(st.PyIEnumeration(node).current_entry).symbolic_value
        return node.get().value

    # -------------------------------- images --------------------------------
    def _grab(self, timeout_ms):
        if self._settings["TriggerMode"] == "Off":
            self._drain()
            return self._next_image(timeout_ms)
        if self._settings.get("TriggerSource", "Software") != "Software":
            return self._next_image(timeout_ms)
        for left in reversed(range(TRIES)):
            try:
                self._drain()               # a late image from an earlier trigger is not this one
                st.PyICommand(self._node("TriggerSoftware")).execute()
                return self._next_image(timeout_ms)
            except Exception as e:
                if not left or self._is_lost():
                    self._close(answering=False)        # the next call reopens the camera
                    raise
                log.debug("grab again: %s", e)

    def _next_image(self, timeout_ms):
        # Short waits, because the SDK can block other Python threads while it waits.
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            left_ms = int((deadline - time.monotonic()) * 1000)
            if left_ms <= 0:
                raise CameraError("no image within %d ms" % timeout_ms)
            buffer = self._retrieve(min(100, left_ms))
            if buffer is None:
                continue
            with buffer:                    # gives the buffer back to the SDK
                if buffer.info.is_incomplete or not buffer.info.is_image_present:
                    raise CameraError("image arrived incomplete, check the network")
                image = self._converter.convert(buffer.get_image())
                data = np.frombuffer(image.get_image_data(), np.uint8)
                return data.reshape(image.height, image.width, 3).copy()

    def _retrieve(self, wait_ms):
        """One waiting image buffer, or None on timeout."""
        try:
            return self._stream.retrieve_buffer(wait_ms)
        except Exception as e:
            if "timeout" in str(e).lower():
                return None
            raise

    def _drain(self):
        for count in range(100):
            buffer = self._retrieve(5)
            if buffer is None:
                return count
            buffer.release()
        return 100


def _scan():
    """Every camera as (interface, index, serial, model). Call with _system_lock held."""
    if Camera._system is None:
        st.initialize()
        Camera._system = st.create_system()
    Camera._system.update_interface_list()
    found = []
    for i in range(Camera._system.interface_count):
        try:                                # one bad network card must not hide the others
            interface = Camera._system.get_interface(i)
            interface.update_device_list()
            for k in range(interface.device_count):
                info = interface.get_device_info(k)
                found.append((interface, k, str(info.serial_number), str(info.model)))
        except Exception as e:
            log.debug("interface %d skipped: %s", i, e)
    return found


def find_cameras():
    """Serial and model of every camera the PC can see: [("12AB345", "STC-MCS122BPOE"), ...]"""
    if st is None:
        log.warning("stapipy is not installed (%s)", _import_error)
        return []
    try:
        with Camera._system_lock:
            return [(serial, model) for _, _, serial, model in _scan()]
    except Exception as e:
        log.warning("SentechSDK did not start: %s", e)
        return []
