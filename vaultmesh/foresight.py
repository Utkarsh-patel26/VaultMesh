"""Rank a short caller-provided neighbourhood and recurring opening patterns."""

from collections import Counter, deque
from itertools import islice


def predict(openings, ordered=(), limit=8, gap=1800):
    """Openings are oldest first. ordered contains nearby ids in browsing order."""
    recent = deque(openings, maxlen=2048)
    if not recent or limit <= 0:
        return []
    current, folder, now = recent.pop()
    follows = Counter()
    trials = 0
    after = None
    for item, _, at in recent:
        if after and 0 <= at - after[0] <= gap:
            depth = after[1]
            if item != current:
                follows[item] += 1 / depth
            after = (after[0], depth + 1) if depth < 4 else None
        else:
            after = None
        if item == current:
            trials += 1
            after = (at, 1)

    scores = {item: (weight / (trials + 1), "history") for item, weight in follows.items()}
    window = list(islice(ordered, 512))
    if current in window:
        pos = window.index(current)
        direction = 1
        streak = 0
        for previous, parent, at in reversed(recent):
            if parent != folder or not 0 <= now - at <= gap or previous not in window:
                break
            delta = pos - window.index(previous)
            if abs(delta) != 1 or (streak and direction != delta):
                break
            streak += 1
            direction = delta
            pos -= delta
            now = at
            if streak == 4:
                break
        pos = window.index(current)
        for distance in range(1, min(32, limit) + 1):
            i = pos + direction * distance
            if not 0 <= i < len(window):
                break
            item = window[i]
            score = (0.28 + streak * 0.16) * 0.8 ** (distance - 1)
            if item != current and score > scores.get(item, (0,))[0]:
                scores[item] = score, "sequence"
    best = sorted(scores, key=lambda item: -scores[item][0])[:min(32, limit)]
    return [dict(id=item, confidence=round(scores[item][0], 4), reason=scores[item][1]) for item in best]
