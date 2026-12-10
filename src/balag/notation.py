"""Small, exact, equal-subdivision pattern grammar, independent of any engine."""
import re
from dataclasses import dataclass
from fractions import Fraction

from .errors import BalagError


@dataclass(frozen=True)
class Hit:
    token: str
    offset: Fraction
    length: Fraction


@dataclass(frozen=True)
class ExpressiveHit(Hit):
    touch: float


def expressive_token(token):
    if '@' not in token:
        return token, None
    match = re.fullmatch(r'([^@]+)@(0(?:\.\d{1,6})?|1(?:\.0{1,6})?)', token)
    if not match or match[1] == '~':
        raise BalagError('Touch uses NOTE@VALUE or x@VALUE, with VALUE in 0..1 and at most six decimals.')
    return match[1], float(match[2])


def midi(token):
    match = re.fullmatch(r"([A-Ga-g])([#b]?)(-?\d)", token)
    if not match:
        raise BalagError(f"Invalid note {token!r}; use x, ~, or a note such as C#3.")
    note, accidental, octave = match.groups()
    n = (int(octave) + 1) * 12 + {"C": 0, "D": 2, "E": 4, "F": 5,
                                      "G": 7, "A": 9, "B": 11}[note.upper()]
    n += {"": 0, "#": 1, "b": -1}[accidental]
    if not 0 <= n <= 127:
        raise BalagError("Notes must be in MIDI range 0..127.")
    return n


def parse(pattern):
    if not isinstance(pattern, str) or not pattern.strip() or len(pattern) > 16384:
        raise BalagError("Pattern must be a nonempty string of at most 16384 characters.")
    tokens = re.findall(r"\[|\]|\*\d+|[^\s\[\]*]+", pattern)
    position = 0

    def sequence(depth=0):
        nonlocal position
        if depth > 12:
            raise BalagError("Pattern groups nest at most 12 levels.")
        nodes = []
        while position < len(tokens) and tokens[position] != "]":
            token = tokens[position]
            position += 1
            if token == "[":
                node = sequence(depth + 1)
                if position >= len(tokens) or tokens[position] != "]":
                    raise BalagError("Pattern has an unclosed [ group.")
                position += 1
            else:
                plain, _ = expressive_token(token)
                if plain not in ("x", "~"):
                    midi(plain)
                node = token
            count = 1
            if position < len(tokens) and tokens[position].startswith("*"):
                count = int(tokens[position][1:])
                position += 1
                if not 1 <= count <= 64:
                    raise BalagError("Pattern repetition must be 1..64.")
            nodes.append((node, count))
        if not nodes:
            raise BalagError("Empty pattern groups are not allowed.")
        return nodes

    tree = sequence()
    if position != len(tokens):
        raise BalagError("Pattern has an unmatched ].")
    hits = []

    def emit(nodes, offset, length):
        slot = length / len(nodes)
        for i, (node, count) in enumerate(nodes):
            for j in range(count):
                start = offset + i * slot + j * slot / count
                if isinstance(node, list):
                    emit(node, start, slot / count)
                elif node != "~":
                    plain, touch = expressive_token(node)
                    hits.append(Hit(plain, start, slot / count) if touch is None else
                                ExpressiveHit(plain, start, slot / count, touch))
                    if len(hits) > 4096:
                        raise BalagError("Pattern expands beyond 4096 hits per bar.")
    emit(tree, Fraction(0), Fraction(1))
    return hits
