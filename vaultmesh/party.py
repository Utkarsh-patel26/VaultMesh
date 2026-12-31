"""Transport-neutral player state. The caller authenticates senders and appoints leaders."""

import math
from collections import deque


class Party:
    def __init__(self, member, leader, clock, epoch=0):
        self.member = member
        self.clock = clock
        self.epoch = epoch - 1
        self.appoint(leader, epoch)

    def appoint(self, leader, epoch):
        if epoch <= self.epoch:
            raise ValueError("Use a new leadership epoch")
        self.leader, self.epoch = leader, epoch
        self.sequence = 0
        self.samples = deque(maxlen=8)
        self.playing = False
        self.position = 0.0
        self.at = self.clock()

    @property
    def offset(self):
        return min(self.samples, default=(0, 0))[1]

    def probe(self):
        return dict(epoch=self.epoch, sent=self.clock())

    def reply(self, probe):
        if self.member != self.leader or probe["epoch"] != self.epoch:
            raise ValueError("Wrong leader")
        return dict(epoch=self.epoch, sent=probe["sent"], remote=self.clock())

    def measure(self, sender, reply):
        if sender == self.leader and self.member != sender and reply["epoch"] == self.epoch:
            rtt = self.clock() - reply["sent"]
            if 0 <= rtt <= 10:
                self.samples.append((rtt, reply["remote"] - reply["sent"] - rtt / 2))

    def target(self):
        elapsed = self.clock() + self.offset - self.at
        return self.position + (max(0, elapsed) if self.playing else 0)

    def command(self, action="state", position=None):
        if self.member != self.leader:
            raise PermissionError("Only the leader can control playback")
        if action not in ("play", "pause", "seek", "state") or (action == "seek" and position is None):
            raise ValueError("Invalid player command")
        point = self.target() if position is None else position
        if point < 0 or not math.isfinite(point):
            raise ValueError("Invalid position")
        self.position, self.at = point, self.clock()
        if action in ("play", "pause"):
            self.playing = action == "play"
        self.sequence += 1
        return dict(epoch=self.epoch, seq=self.sequence, position=point, at=self.at, playing=self.playing)

    def receive(self, sender, state):
        if (sender != self.leader or self.member == sender or state["epoch"] != self.epoch
                or state["seq"] <= self.sequence):
            return False
        if not math.isfinite(state["at"]) or not math.isfinite(state["position"]) or state["position"] < 0:
            return False
        self.sequence = state["seq"]
        self.at, self.position, self.playing = state["at"], state["position"], state["playing"]
        return True

    def correction(self, actual):
        target = self.target()
        delta = target - actual
        seek = abs(delta) > (1 if self.playing else 0.05)
        speed = 1.0
        if self.playing and not seek and abs(delta) > 0.08:
            speed += max(-0.05, min(0.05, delta / 5))
        return dict(playing=self.playing, seek=target if seek else None, rate=speed)
