import random


def resolve_seed(value, *, as_string=False, randomize=False):
    """Preserve unsigned 64-bit literal or linked seeds; randomize only on opt-in."""
    if type(value) is int:
        number = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal():
        number = int(value)
    else:
        raise ValueError(f"Expected unsigned 64-bit decimal seed, got {value!r}")
    if not 0 <= number < 2**64:
        raise ValueError(f"Seed outside unsigned 64-bit range: {value!r}")
    if randomize:
        number = random.getrandbits(64)
    return str(number) if as_string else number
