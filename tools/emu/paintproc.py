"""The bench's painter, in a process of its own.

Why (2026-11-20): painting a menu frame costs about a second of Python. As a thread of the
bench it shared Python's one lock with the emulator, whose hooks need that lock about a
million times per pretend second: while a frame was painted the emulator all but stood
still, and a button press took ten seconds and more to show. A separate process has its own
lock (and its own processor core).

worker() is the child: it gets the firmware's drawing calls frame by frame (vglog records),
paints them with vgrender.Renderer and sends back the picture as PNG bytes.
Messages in:  ('paint', [records of whole frames])   ('load', pickled state)   ('dump', None)
              ('overlay', (visible rows, colour table) or None)   ('stop', None)
              ('under', (PNG, window) or None)   ('sheet', (on, ground))
The firmware draws on two sheets (vgrender.Renderer.sheet_of, 2026-11-23): each frame is
painted on the one its swap names, and while the bench says ('sheet', True) - the picture
plane is on the second sheet, Playback's thumbnail views - the picture is the screen
graphics over the second sheet.
The overlay (2026-11-21) is the camera's second screen layer (osdlayer.py): the bench sends
it whenever it changes, and every picture from then on has it laid over the painted one.
Messages out: ('pic', png bytes or None, stats, number of paint / load messages it covers)
              ('dump', pickled state)
Everything painted is [EMU + INF]: our reading of the OpenVG rules, not the camera's engine.
"""
import io
import os
import pickle
import queue
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

# While the painter is behind it paints every waiting frame (each one builds on the one
# before, so none may be left out) but does not make a picture of each. It used to make one
# picture per batch, however long the batch: a long backlog showed nothing and then jumped.
# Now a picture is made at least this often on the way (a picture costs about 8 ms).
PIC_EVERY_S = 0.05
PIC_EVERY_N = 10


def worker(inq, outq, size=(1024, 768), crop=(0, 0, 720, 480), bg=(48, 48, 48)):
    import numpy as np
    from PIL import Image
    import osdlayer
    import picplane
    import vgrender
    r = vgrender.Renderer(*size)
    frames = calls = serial = 0
    layer = None                                     # the overlay as float RGBA, or None
    under = None                                     # the played picture (PIL RGB) or None: picplane.py
    under_win = None                                 # where the firmware puts it: (x, y, w, h) or None
    sheet2 = False                                   # the picture plane is on the second sheet
    ground = 0.0                                     # picplane.ground, sent with 'sheet'
    places = None                                    # where it covers something (osdlayer.solid_places)
    covered = 0                                      # messages not yet answered with a picture
    last = time.perf_counter()

    def picture():
        nonlocal covered, last, serial
        shapes = sum(r.painted.values())
        png = None
        if shapes:
            buf = io.BytesIO()
            sheet = r.second_picture() if sheet2 else None
            if sheet is not None:                    # Playback's thumbnail views: over the second sheet
                x0, y0, cw, ch = crop
                im = Image.fromarray(picplane.compose_sheet(r.img[y0:y0 + ch, x0:x0 + cw].astype(np.float32), sheet, ground), 'RGB')
            elif under is not None:                  # Playback: the screen graphics over the picture
                x0, y0, cw, ch = crop
                im = Image.fromarray(picplane.compose(r.img[y0:y0 + ch, x0:x0 + cw].astype(np.float32), under, under_win, ground), 'RGB')
            else:
                im = r.picture(crop=crop, bg=bg)
            if layer is not None and layer.shape[:2] == (im.height, im.width):
                im = Image.fromarray(osdlayer.blend_at(np.asarray(im), layer, places), 'RGB')
            im.save(buf, format='PNG', compress_level=vgrender.PNG_LEVEL)
            png = buf.getvalue()
            serial += 1
        # serial: the number of this picture. frames only counts the firmware's drawn
        # frames; a picture made because the overlay changed has the same frames as the last
        outq.put(('pic', png, {'frames': frames, 'calls': calls, 'shapes': shapes, 'serial': serial,
                               'overlay': layer is not None,
                               'skipped': sum(r.skipped.values()),
                               'skipped_what': dict(r.skipped.most_common(6))}, covered))
        covered, last = 0, time.perf_counter()

    while True:
        batch = [inq.get()]
        while True:                                  # behind: paint all that wait
            try:
                batch.append(inq.get_nowait())
            except queue.Empty:
                break
        since = 0                                    # frames painted since the last picture
        for i, (kind, data) in enumerate(batch):
            if kind == 'stop':
                return
            if kind == 'paint':
                r.paint_frames(data)                 # each frame on its own sheet; a bad call is counted
                calls += len(data)
                frames += 1
                covered += 1
                since += 1
                if i < len(batch) - 1 and (since >= PIC_EVERY_N or time.perf_counter() - last >= PIC_EVERY_S):
                    picture()
                    since = 0
            elif kind == 'load':
                r, frames, calls = pickle.loads(data)
                covered += 1
            elif kind == 'under':
                try:
                    if isinstance(data, tuple):      # (PNG, window): picplane.window()
                        data, under_win = data
                    else:
                        under_win = None
                    under = None if data is None else Image.open(io.BytesIO(data)).convert('RGB')
                except Exception as e:               # a bad picture must not end the painter
                    under = None
                    r.skipped['picture error: %s' % type(e).__name__] += 1
                covered += 1
            elif kind == 'sheet':                    # (the plane is on the second sheet, the ground's grey)
                sheet2, ground = (bool(data[0]), float(data[1])) if isinstance(data, tuple) else (bool(data), 0.0)
                covered += 1
            elif kind == 'overlay':
                try:
                    layer = None if data is None else osdlayer.to_rgba(*data)
                    places = None if layer is None else osdlayer.solid_places(layer)
                except Exception as e:               # a bad overlay must not end the picture
                    layer = None
                    r.skipped['overlay error: %s' % type(e).__name__] += 1
                covered += 1
            elif kind == 'dump':
                outq.put(('dump', pickle.dumps((r, frames, calls), protocol=pickle.HIGHEST_PROTOCOL)))
        if covered:
            picture()
