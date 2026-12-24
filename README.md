# sentech-camera

One Python file for OMRON SENTECH cameras: change settings, take images.
Built on `stapipy` (SentechSDK), based on the camera code in `msislab/kjj`.

## Setup

1. Install SentechSDK on the PC. Check that its viewer, StViewer, shows the camera, then close StViewer:
   only one program can control a camera at a time.
2. Install the `stapipy` wheel that comes with the SDK. It must match your Python version
   (`cp310` = Python 3.10, `cp312` = Python 3.12). It is not on PyPI.
3. `pip install -r requirements.txt`
4. Set `SERIAL` and the starting settings at the top of `sentech.py`.
5. `python test_sentech.py` saves `dark.png` and `bright.png`.

## Use

Copy `sentech.py` into your project.

```python
from sentech import Camera

cam = Camera()                   # or Camera("12AB345")

cam.exposure(2500)               # microseconds
cam.gain(90)                     # camera units

image = cam.grab()               # numpy image, BGR
if image is None:
    print("Camera issue:", cam.error)

cam.close()
```

| Call | Does | Returns |
|---|---|---|
| `exposure(us)` | Exposure time in microseconds, auto exposure off | `True` / `False` |
| `gain(value)` | Gain in camera units, auto gain off | `True` / `False` |
| `trigger(source)` | `"Software"`, `"Off"` or an input such as `"Line0"` | `True` / `False` |
| `roi(x, y, width, height)` | Image area | `True` / `False` |
| `set(name, value)` | Any other setting, by its name in StViewer | `True` / `False` |
| `get(name)` | Read a setting from the camera | value / `None` |
| `grab()` | Take one image | image / `None` |
| `flush()` | Throw away waiting images | `True` / `False` |
| `close()` | Release the camera. The next call reopens it | |
| `find_cameras()` | Serial and model of every camera seen | list |

## Trigger modes

| Mode | What `grab()` does |
|---|---|
| `"Software"` | Triggers the camera and returns that image. Tries 3 times |
| `"Off"` | Camera runs freely, returns a new image |
| `"Line0"` etc. | Returns the oldest waiting image, or waits for the next input signal |

Use `"Software"` when the light or exposure was just changed: the image is always taken after the call.

## When something goes wrong

Nothing raises, so a camera problem cannot crash the main program.
**The main program must check for `None` and `False`.** The reason is in `cam.error` and is logged as a warning.

- A value outside the camera's range is refused, not changed silently.
- An image with missing data is never returned.
- If the camera is lost, the next call reopens it and restores all settings.
  After a failed try it waits 5 s before the next one, and calls in between fail at once.
- A failed software `grab()` takes up to about 1.8 s (3 tries of 0.6 s). Searching for a lost camera can also
  take a few seconds and can hold up other Python threads, because the SDK blocks them.

## Several cameras

Make one `Camera("serial")` for each. They can be used from different threads.
If several GigE cameras share one network port and images arrive incomplete, limit each camera's
stream with `set("GevSCPD", ticks)` (delay between packets).

## Status

Tested against a simulated SDK only. Not yet run on a real camera.
