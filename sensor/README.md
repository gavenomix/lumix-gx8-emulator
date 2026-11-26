# sensor/ - what the pretend camera "sees"

With live view on (`bench.py --live`, `start-bench.bat`) the emulated firmware switches its
picture layer on, and the bench lays a still picture under the screen graphics where the
real camera shows the live picture (`tools/emu/exp_sensor.py`).

- Put ONE picture file here (JPEG, PNG, ...). The first file by name is used.
- No file here: a built-in test chart (colour bars, grey ramp, a small scene).
- Exposure, white balance, focus and zoom do not change the picture: the emulator has no
  sensor and processes no picture. Where and when the picture shows is the firmware's doing.
- The Photo Style does change it (tone curve, colour strength, Monochrome): the firmware's own
  numbers, applied by a guess of ours (`tools/emu/exp_look.py`). Your file is taken as "what
  Standard gives"; it is not what a real GX8 would make of the scene.
- Everything in this folder except this file is kept out of git (`.gitignore`).
