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


PLAYED = {"aac", "mp3", "opus", "flac"}  # other sound, such as AC3 and DTS, is converted, because browsers are silent with it


def remux(file, sink, audio_index, start=0.0):
    """The picture as it is, with one sound track, from the key frame before `start`. Returns nothing; `sink` gets fragmented MP4."""
    import av

    file.seek(0)
    with av.open(file, "r") as source:
        video = source.streams.video[0]
        audio = next((s for s in source.streams.audio if s.index == audio_index), None)
        if audio is None:
            raise ValueError("Choose an audio stream index")
        if start > 0:
            source.seek(int(start / video.time_base) + (video.start_time or 0), stream=video, backward=True)
        flags = {"movflags": "frag_keyframe+empty_moov+default_base_moof"}
        with av.open(sink, "w", format="mp4", options=flags) as dest:
            picture = dest.add_stream_from_template(video)
            convert = audio.codec_context.name not in PLAYED
            if convert:
                sound = dest.add_stream("aac", rate=48000, layout="stereo")
                sound.codec_context.bit_rate = 192_000
                level = av.AudioResampler("fltp", "stereo", 48000)
            else:
                sound = dest.add_stream_from_template(audio)
            zero = None if start > 0 else (source.start_time or 0) / av.time_base  # seconds of the first picture; everything is moved so that it plays from 0
            for packet in source.demux(video, audio):
                if packet.stream is video:
                    if packet.dts is None or not packet.size:
                        continue
                    if zero is None:
                        if not packet.is_keyframe:
                            continue
                        zero = float(packet.dts * packet.time_base)
                    shift = round(zero / packet.time_base)
                    packet.pts, packet.dts, packet.stream = packet.pts - shift, packet.dts - shift, picture
                    dest.mux(packet)
                elif zero is None or start > 0 and packet.pts is not None and float(packet.pts * packet.time_base) < zero:
                    continue
                elif convert:
                    for frame in packet.decode():
                        frame.pts = None if frame.pts is None else frame.pts - round(zero / frame.time_base)
                        for piece in level.resample(frame):
                            dest.mux(sound.encode(piece))
                elif packet.dts is not None and packet.size:
                    shift = round(zero / packet.time_base)
                    packet.pts, packet.dts, packet.stream = packet.pts - shift, packet.dts - shift, sound
                    dest.mux(packet)
            if convert:
                dest.mux(sound.encode(None))
