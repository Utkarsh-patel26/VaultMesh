"""Sparse JPEG previews and packet-only fragmented MP4 output."""

import io
import math


def pictures(file, times, width=240):
    import av

    times = list(times)
    if len(times) > 128 or not 1 <= width <= 1024 or any(t < 0 or not math.isfinite(t) for t in times):
        raise ValueError("Choose up to 128 nonnegative times and a width of 1 to 1024")
    if not times:
        return []
    found = {}
    file.seek(0)
    with av.open(file, "r") as source:
        video = source.streams.video[0]
        start = video.start_time or 0
        previous = -math.inf
        frames = iter(())
        for target in sorted(set(times)):
            if target - previous > 1:
                source.seek(start + int(target / video.time_base), stream=video, backward=True)
                frames = source.decode(video)
            if target > previous:
                for frame in frames:
                    if frame.pts is None:
                        continue
                    previous = float((frame.pts - start) * video.time_base)
                    if previous >= target:
                        break
                else:
                    found[target] = None
                    continue
            scale = min(1, width / max(frame.width, frame.height))
            size = tuple(max(1, round(v * scale)) for v in (frame.width, frame.height))
            buffer = io.BytesIO()
            frame.to_image(width=size[0], height=size[1]).save(buffer, format="JPEG", quality=80)
            found[target] = buffer.getvalue()
    return [found[t] for t in times]


def remux(file, sink, audio_index):
    import av

    file.seek(0)
    with av.open(file, "r") as source:
        video = source.streams.video[0]
        audio = next((s for s in source.streams.audio if s.index == audio_index), None)
        if audio is None:
            raise ValueError("Choose an audio stream index")
        flags = {"movflags": "frag_keyframe+empty_moov+default_base_moof"}
        with av.open(sink, "w", format="mp4", options=flags) as dest:
            streams = {s.index: dest.add_stream_from_template(s) for s in (video, audio)}
            for packet in source.demux(video, audio):
                if packet.dts is not None and packet.size:
                    packet.stream = streams[packet.stream.index]
                    dest.mux(packet)
