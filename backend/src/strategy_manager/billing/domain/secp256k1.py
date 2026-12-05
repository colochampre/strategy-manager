"""secp256k1 on public points only (paid-plans PP.5b, D19).

Enough of the curve for BIP32's public child derivation: decompressing a 33-byte public key,
adding two points and multiplying a point (the generator included) by a scalar. Nothing here
holds a private key: a scalar that reaches ``multiply`` is the public ``I_L`` of a
derivation, or, in the owner's home script, a key that never leaves that script.

Affine coordinates with Python integers, double-and-add. A deposit address is derived once
per user and network, so there is nothing to gain from a faster, harder-to-read form.
"""

P = 2**256 - 2**32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
GX = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798
GY = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8

#: The point at infinity, the identity of the addition.
Point = tuple[int, int] | None

G: Point = (GX, GY)


class InvalidPointError(ValueError):
    """The bytes are not a point on the curve."""


def decompress(data: bytes) -> tuple[int, int]:
    """The point a 33-byte compressed public key names."""
    if len(data) != 33 or data[0] not in (2, 3):
        raise InvalidPointError("not a compressed secp256k1 public key")
    x = int.from_bytes(data[1:], "big")
    if x >= P:
        raise InvalidPointError("x is not a field element")
    y = pow((pow(x, 3, P) + 7) % P, (P + 1) // 4, P)
    if y * y % P != (pow(x, 3, P) + 7) % P:
        raise InvalidPointError("x is not on the curve")
    if (y & 1) != (data[0] & 1):
        y = P - y
    return x, y


def compress(point: tuple[int, int]) -> bytes:
    """The 33-byte compressed form of a point."""
    x, y = point
    return bytes([2 + (y & 1)]) + x.to_bytes(32, "big")


def uncompressed(point: tuple[int, int]) -> bytes:
    """The 64 bytes ``x || y`` an address hashes (no ``0x04`` prefix)."""
    return point[0].to_bytes(32, "big") + point[1].to_bytes(32, "big")


def add(a: Point, b: Point) -> Point:
    if a is None:
        return b
    if b is None:
        return a
    (x1, y1), (x2, y2) = a, b
    if x1 == x2:
        if (y1 + y2) % P == 0:
            return None
        slope = 3 * x1 * x1 * pow(2 * y1, -1, P) % P
    else:
        slope = (y2 - y1) * pow(x2 - x1, -1, P) % P
    x3 = (slope * slope - x1 - x2) % P
    return x3, (slope * (x1 - x3) - y1) % P


def multiply(point: Point, scalar: int) -> Point:
    """``scalar * point`` by double-and-add; ``scalar`` is reduced modulo the group order."""
    scalar %= N
    result: Point = None
    addend = point
    while scalar:
        if scalar & 1:
            result = add(result, addend)
        addend = add(addend, addend)
        scalar >>= 1
    return result
