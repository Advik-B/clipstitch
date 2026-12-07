from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field

from clipstitch.matching import Match
from clipstitch.media import Clip

CONSISTENCY_TOLERANCE = 2


@dataclass
class Segment:
    clip: Clip
    start: int
    end: int

    @property
    def frames(self) -> int:
        return self.end - self.start


@dataclass
class Group:
    segments: list[Segment]
    redundant: list[Clip] = field(default_factory=list)

    @property
    def frames(self) -> int:
        return sum(s.frames for s in self.segments)

    @property
    def sources(self) -> list[Clip]:
        return [s.clip for s in self.segments] + self.redundant


def assemble(clips: list[Clip], matches: list[Match]) -> tuple[list[Group], list[str]]:
    """Place matched clips on a shared timeline and pick the fewest clips that cover it.

    Matches are added strongest first into a spanning forest, so each connected set of clips
    gets one consistent frame position per clip. Matches that close a loop are only used to
    check that positions agree.
    """
    parent = list(range(len(clips)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    tree: dict[int, list[tuple[int, int]]] = defaultdict(list)
    loops: list[Match] = []
    for match in sorted(matches, key=lambda m: m.dist):
        ra, rb = find(match.a), find(match.b)
        if ra == rb:
            loops.append(match)
            continue
        parent[rb] = ra
        tree[match.a].append((match.b, match.lag))
        tree[match.b].append((match.a, -match.lag))

    components: dict[int, list[int]] = defaultdict(list)
    for i in range(len(clips)):
        components[find(i)].append(i)

    groups: list[Group] = []
    warnings: list[str] = []
    for members in components.values():
        if len(members) < 2:
            continue
        root = min(members)
        pos = {root: 0}
        queue = deque([root])
        while queue:
            node = queue.popleft()
            for other, lag in tree[node]:
                if other not in pos:
                    pos[other] = pos[node] + lag
                    queue.append(other)

        for match in loops:
            if match.a in pos and abs(pos[match.b] - pos[match.a] - match.lag) > CONSISTENCY_TOLERANCE:
                warnings.append(
                    f"{clips[match.a].name} and {clips[match.b].name} disagree on their offset by "
                    f"{abs(pos[match.b] - pos[match.a] - match.lag)} frames"
                )

        shift = min(pos.values())
        start = {i: pos[i] - shift for i in members}
        end = {i: start[i] + clips[i].frames for i in members}

        def rank(i: int, end: dict[int, int] = end) -> tuple[int, int, int]:
            return end[i], clips[i].pixels, -i

        chosen = [max((i for i in members if start[i] == 0), key=rank)]
        reach = end[chosen[0]]
        while True:
            candidates = [i for i in members if start[i] <= reach < end[i]]
            if not candidates:
                break
            chosen.append(max(candidates, key=rank))
            reach = end[chosen[-1]]

        # Cut in the middle of each overlap so neither clip contributes its edge frames.
        bounds = [0]
        bounds += [(start[y] + end[x]) // 2 for x, y in zip(chosen, chosen[1:])]
        bounds.append(end[chosen[-1]])
        segments = [
            Segment(clips[c], bounds[k] - start[c], bounds[k + 1] - start[c])
            for k, c in enumerate(chosen)
            if bounds[k + 1] > bounds[k]
        ]
        used = {s.clip.index for s in segments}
        redundant = [clips[i] for i in sorted(members) if i not in used]
        groups.append(Group(segments, redundant))

    groups.sort(key=lambda g: (g.segments[0].clip.mtime_ns, g.segments[0].clip.name))
    return groups, warnings
