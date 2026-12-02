"""Independent timestamp reader for the real-device tests.

Parses MP4/MOV boxes (mdhd, stts, ctts, elst, moof/traf/trun) and MPEG-TS
packet headers straight from the bytes, without ffmpeg, so it can check the
file-reading code that ffmpeg and ffprobe share.
"""
import struct
from fractions import Fraction


# ------------------------------------------------------------------ MP4 / MOV
def _boxes(b, o, e):
    while o + 8 <= e:
        size, typ = struct.unpack(">I4s", b[o:o + 8])
        h = 8
        if size == 1:
            size = struct.unpack(">Q", b[o + 8:o + 16])[0]
            h = 16
        elif size == 0:
            size = e - o
        if size < h or o + size > e:
            return
        yield typ.decode("latin1"), o + h, o + size
        o += size


def _find(b, o, e, path):
    for t, s, end in _boxes(b, o, e):
        if t == path[0]:
            if len(path) == 1:
                yield s, end
            else:
                yield from _find(b, s, end, path[1:])


def _full(b, s):
    return b[s], s + 4      # version, payload start


def mp4_tracks(path):
    b = open(path, "rb").read()
    out = []
    moov = next(_find(b, 0, len(b), ["moov"]), None)
    if moov is None:
        return out
    mvhd = next(_find(b, *moov, ["mvhd"]), None)
    v, p = _full(b, mvhd[0])
    movie_ts = struct.unpack(">I", b[p + (8 if v == 0 else 16):p + (12 if v == 0 else 20)])[0]
    trex = {}
    for s, e in _find(b, *moov, ["mvex", "trex"]):
        _, p = _full(b, s)
        tid, _sdi, dur, _sz, _fl = struct.unpack(">IIIII", b[p:p + 20])
        trex[tid] = dur
    for ts_, te in _find(b, *moov, ["trak"]):
        hdlr = next(_find(b, ts_, te, ["mdia", "hdlr"]), None)
        if not hdlr or b[hdlr[0] + 8:hdlr[0] + 12] != b"vide":
            continue
        tk = next(_find(b, ts_, te, ["tkhd"]))
        v, p = _full(b, tk[0])
        tid = struct.unpack(">I", b[p + (8 if v == 0 else 16):p + (12 if v == 0 else 20)])[0]
        w, h = struct.unpack(">II", b[tk[1] - 8:tk[1]])
        md = next(_find(b, ts_, te, ["mdia", "mdhd"]))
        v, p = _full(b, md[0])
        timescale = struct.unpack(">I", b[p + (8 if v == 0 else 16):p + (12 if v == 0 else 20)])[0]
        stbl = next(_find(b, ts_, te, ["mdia", "minf", "stbl"]))
        durs = []
        for s, e in _find(b, *stbl, ["stts"]):
            _, p = _full(b, s)
            n = struct.unpack(">I", b[p:p + 4])[0]
            for i in range(n):
                c, d = struct.unpack(">II", b[p + 4 + 8 * i:p + 12 + 8 * i])
                durs += [d] * c
        offs = []
        for s, e in _find(b, *stbl, ["ctts"]):
            v, p = _full(b, s)
            n = struct.unpack(">I", b[p:p + 4])[0]
            for i in range(n):
                c, o_ = struct.unpack(">Ii", b[p + 4 + 8 * i:p + 12 + 8 * i])
                offs += [o_] * c
        dts, t = [], 0
        for d in durs:
            dts.append(t)
            t += d
        # fragments (moof/traf/tfdt/trun) for this track
        for ms, me in _find(b, 0, len(b), ["moof"]):
            for fs, fe in _find(b, ms, me, ["traf"]):
                th = next(_find(b, fs, fe, ["tfhd"]))
                fl = struct.unpack(">I", b[th[0]:th[0] + 4])[0] & 0xFFFFFF
                if struct.unpack(">I", b[th[0] + 4:th[0] + 8])[0] != tid:
                    continue
                q = th[0] + 8
                if fl & 0x1: q += 8
                if fl & 0x2: q += 4
                default_dur = trex.get(tid, 0)
                if fl & 0x8:
                    default_dur = struct.unpack(">I", b[q:q + 4])[0]
                base = None
                for ds, de in _find(b, fs, fe, ["tfdt"]):
                    v, p = _full(b, ds)
                    base = struct.unpack(">Q" if v else ">I", b[p:p + (8 if v else 4)])[0]
                if base is not None:
                    t = base
                for rs, re_ in _find(b, fs, fe, ["trun"]):
                    v = b[rs]
                    fl2 = struct.unpack(">I", b[rs:rs + 4])[0] & 0xFFFFFF
                    n = struct.unpack(">I", b[rs + 4:rs + 8])[0]
                    q = rs + 8
                    if fl2 & 0x1: q += 4
                    if fl2 & 0x4: q += 4
                    for _ in range(n):
                        d = default_dur
                        if fl2 & 0x100: d = struct.unpack(">I", b[q:q + 4])[0]; q += 4
                        if fl2 & 0x200: q += 4
                        if fl2 & 0x400: q += 4
                        co = 0
                        if fl2 & 0x800:
                            co = struct.unpack(">i" if v else ">I", b[q:q + 4])[0]; q += 4
                        dts.append(t)
                        offs.append(co)
                        t += d
        if len(offs) < len(dts):
            offs += [0] * (len(dts) - len(offs))
        pts = [d + o_ for d, o_ in zip(dts, offs)]
        edits = []
        for s, e in _find(b, ts_, te, ["edts", "elst"]):
            v, p = _full(b, s)
            n = struct.unpack(">I", b[p:p + 4])[0]
            for i in range(n):
                if v == 1:
                    sd, mt = struct.unpack(">Qq", b[p + 4 + 20 * i:p + 20 + 20 * i])
                else:
                    sd, mt = struct.unpack(">Ii", b[p + 4 + 12 * i:p + 12 + 12 * i])
                edits.append((sd, mt))
        out.append(dict(track_id=tid, timescale=timescale, movie_timescale=movie_ts, width=w >> 16,
                        height=h >> 16, pts=pts, edits=edits, fragmented=bool(trex)))
    return out


def mp4_presented(track):
    """Presentation times (Fractions, relative to first shown frame) after the edit list."""
    ts = track["timescale"]
    pts = sorted(track["pts"])
    real = [(sd, mt) for sd, mt in track["edits"] if mt != -1]
    if len(real) == 1:
        sd, mt = real[0]
        end = mt + Fraction(sd * ts, track["movie_timescale"]) if sd else None
        pts = [p for p in pts if p >= mt and (end is None or p < end)] or pts
    elif len(real) > 1:
        return None, "multiple edits"
    return [Fraction(p - pts[0], ts) for p in pts], None


# ------------------------------------------------------------------ MPEG-TS
def ts_video_pts(path):
    b = open(path, "rb").read()
    stride = 188
    start = 0
    if b[0] != 0x47 and len(b) > 196 and b[4] == 0x47 and b[196] == 0x47:
        stride, start = 192, 4          # M2TS/MTS: 4-byte timestamp before each packet
    pmt_pids, video_pid, pts = set(), None, []
    o = start - stride
    while True:
        o += stride
        if o > len(b) - 188:
            break
        if b[o] != 0x47:
            # lost sync (bytes missing or inserted): find the next offset where
            # two packets in a row start with the sync byte, as a TS reader does
            o = next((i for i in range(o + 1, len(b) - stride)
                      if b[i] == 0x47 and b[i + stride] == 0x47), len(b)) - stride
            continue
        pid = ((b[o + 1] & 0x1F) << 8) | b[o + 2]
        pusi = b[o + 1] & 0x40
        afc = (b[o + 3] >> 4) & 3
        p = o + 4
        if afc & 2:
            p += 1 + b[p]
        if not afc & 1 or p >= o + 188:
            continue
        if pid == 0 and pusi:                       # PAT
            p += 1 + b[p]
            sl = ((b[p + 1] & 0x0F) << 8) | b[p + 2]
            for i in range(p + 8, p + 3 + sl - 4, 4):
                if struct.unpack(">H", b[i:i + 2])[0] != 0:
                    pmt_pids.add(((b[i + 2] & 0x1F) << 8) | b[i + 3])
        elif pid in pmt_pids and pusi and video_pid is None:  # PMT
            p += 1 + b[p]
            sl = ((b[p + 1] & 0x0F) << 8) | b[p + 2]
            pil = ((b[p + 10] & 0x0F) << 8) | b[p + 11]
            i = p + 12 + pil
            while i < p + 3 + sl - 4:
                st = b[i]
                epid = ((b[i + 1] & 0x1F) << 8) | b[i + 2]
                if st in (0x01, 0x02, 0x10, 0x1B, 0x24) and video_pid is None:
                    video_pid = epid
                i += 5 + (((b[i + 3] & 0x0F) << 8) | b[i + 4])
        elif pid == video_pid and pusi and b[p:p + 3] == b"\x00\x00\x01":
            if b[p + 7] & 0x80:
                q = p + 9
                v = (((b[q] >> 1) & 7) << 30) | (b[q + 1] << 22) | ((b[q + 2] >> 1) << 15) \
                    | (b[q + 3] << 7) | (b[q + 4] >> 1)
                pts.append(v)
    # Unwrap the 33-bit clock: take each value's copy (v + k * 2**33) nearest the
    # previous one. Frames arrive in decode order, so a B-frame read after the
    # wrap can still belong before it.
    out = []
    for v in pts:
        if out:
            v += round((out[-1] - v) / 2 ** 33) * 2 ** 33
        out.append(v)
    return out
