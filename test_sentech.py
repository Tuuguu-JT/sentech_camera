"""Shows how to use sentech.py. Saves two images: dark.png and bright.png."""
import cv2

from sentech import Camera, find_cameras

print("Cameras found:", find_cameras())

cam = Camera()                      # or Camera("12AB345")

for name, microseconds in (("dark.png", 500), ("bright.png", 5000)):
    print("Exposure", microseconds, "->", cam.exposure(microseconds))
    image = cam.grab()
    if image is None:
        print("No image:", cam.error)
    else:
        cv2.imwrite(name, image)
        print("Saved", name, image.shape, "mean brightness %.1f" % image.mean())

cam.close()
