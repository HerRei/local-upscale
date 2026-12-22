"""G9 probe: check_scan on the truncated VP9 clip of test_truncated_video_reports_note_and_real_duration.

usage: python -X faulthandler g9_probe.py MODE
MODE: make     - write the clips (full.mp4, truncated.mp4) and describe the decoded frames
      localsr  - localsr.core.video_normalization.check_scan exactly as check_video_scan feeds it
      full     - the same on the untruncated clip
      copy     - check_scan, but each graph gets its own frame.reformat() copy
      idet     - only the idet graph
      fm-tff   - only the fieldmatch(tff)+idet graph
      nopts    - check_scan without overwriting frame.pts
      list     - decode to a list first (frames outlive the decoder), then check_scan
"""

import faulthandler
import os
import sys

faulthandler.enable()
import av  # noqa: E402
import numpy as np  # noqa: E402

HERE = os.environ.get("PROBE_DIR", os.getcwd())
FULL = os.path.join(HERE, "full.mp4")
TRUNC = os.path.join(HERE, "truncated.mp4")


def make():
    with av.open(FULL, mode="w", format="mp4", options={"movflags": "faststart"}) as c:
        s = c.add_stream("libvpx-vp9", rate=25)
        s.width, s.height, s.pix_fmt = 64, 64, "yuv420p"
        rng = np.random.default_rng(42)
        for i in range(50):
            rgb = rng.integers(0, 255, (64, 64, 3), dtype=np.uint8)
            f = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            f.pts = i
            for p in s.encode(f):
                c.mux(p)
        for p in s.encode():
            c.mux(p)
    raw = open(FULL, "rb").read()
    open(TRUNC, "wb").write(raw[: int(len(raw) * 0.55)])
    with av.open(TRUNC) as c:
        st = c.streams.video[0]
        print("codec", st.codec_context.name, "threads", st.codec_context.thread_type, flush=True)
        for n, f in enumerate(c.decode(st)):
            planes = [(p.width, p.height, p.line_size, p.buffer_size) for p in f.planes]
            print(n, f.format.name, f.width, f.height, f.pts, f.key_frame, planes, flush=True)


def frames_of(path):
    c = av.open(path)
    return c, c.decode(c.streams.video[0])


def main():
    mode = sys.argv[1]
    print("mode", mode, "av", av.__version__, av.library_versions, flush=True)
    if mode == "make":
        make()
        return
    from localsr.core import video_normalization as vn

    path = FULL if mode == "full" else TRUNC
    if mode == "copy":
        real_push = av.filter.Graph.push
        av.filter.Graph.push = lambda g, f: real_push(g, None if f is None else f.reformat())
    if mode in ("idet", "fm-tff"):
        real = vn._filter_graph_without_rate
        vn._filter_graph_without_rate = lambda t, chain: (
            real(t, chain) if (mode == "fm-tff" and "tff" in chain[0][1]) else _Null()
        )
        if mode == "fm-tff":
            vn._single_filter_graph = lambda *a: _Null()
    if mode == "big":
        make_clip(BIG, 320, 180)
        path = BIG
    container, frames = frames_of(path)
    if mode == "single-thread":
        container.close()
        container = av.open(path)
        stream = container.streams.video[0]
        stream.thread_type = "NONE"
        stream.thread_count = 1
        frames = container.decode(stream)
    with container:
        source = frames
        if mode in ("list", "listpop"):
            source = list(__import__("itertools").islice(frames, 32))
        if mode == "listpop":
            source = _Popping(source)
        if mode.startswith("hold"):
            source = _Holding(frames, int(mode[4:]))
        if mode == "clone":
            source = (_clone(f) for f in frames)
        if mode == "writable":
            source = (_writable(f) for f in frames)
        if mode == "nopts":
            source = _KeepPts(source)
        print("result", vn.check_scan(__import__("itertools").islice(source, 120)), flush=True)
    print("DONE", mode, flush=True)


BIG = os.path.join(HERE, "big.mp4")


def make_clip(path, width, height):
    with av.open(path, mode="w", format="mp4") as c:
        s = c.add_stream("libvpx-vp9", rate=25)
        s.width, s.height, s.pix_fmt = width, height, "yuv420p"
        rng = np.random.default_rng(7)
        for i in range(40):
            rgb = rng.integers(0, 255, (height, width, 3), dtype=np.uint8)
            f = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            f.pts = i
            for p in s.encode(f):
                c.mux(p)
        for p in s.encode():
            c.mux(p)


def _clone(frame):
    """A frame with its own buffers (not the decoder's)."""
    copy = av.VideoFrame.from_ndarray(frame.to_ndarray(format="yuv420p"), format="yuv420p")
    copy.pts, copy.time_base = frame.pts, frame.time_base
    return copy


def _writable(frame):
    frame.make_writable()
    return frame


class _Popping:
    def __init__(self, items):
        self.items = list(reversed(items))

    def __iter__(self):
        return self

    def __next__(self):
        if not self.items:
            raise StopIteration
        return self.items.pop()


class _Holding:
    def __init__(self, frames, keep):
        self.frames, self.held = iter(frames), __import__("collections").deque(maxlen=keep)

    def __iter__(self):
        return self

    def __next__(self):
        frame = next(self.frames)
        self.held.append(frame)
        return frame


class _Null:
    def push(self, frame):
        pass

    def pull(self):
        raise av.error.EOFError(0, "null")


class _KeepPts:
    """Frames whose pts assignment is ignored."""

    def __init__(self, frames):
        self.frames = iter(frames)

    def __iter__(self):
        return self

    def __next__(self):
        frame = next(self.frames)
        return _Frame(frame)


class _Frame:
    def __init__(self, frame):
        object.__setattr__(self, "_f", frame)

    def __getattr__(self, name):
        return getattr(self._f, name)

    def __setattr__(self, name, value):
        if name != "pts":
            setattr(self._f, name, value)


if __name__ == "__main__":
    main()
