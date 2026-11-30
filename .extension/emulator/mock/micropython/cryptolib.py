"""MicroPython ``cryptolib`` module emulator: AES in pure Python.

Supports 128/192/256-bit keys in ECB (mode 1), CBC (mode 2) and CTR (mode 6).
Written for correctness and clarity, not speed.

See: https://docs.micropython.org/en/latest/library/cryptolib.html
"""

MODE_ECB = 1
MODE_CBC = 2
MODE_CTR = 6


def _build_sbox() -> tuple:
    """Generate the AES S-box and its inverse (Rijndael, GF(2^8))."""
    sbox = [0] * 256
    p = q = 1
    while True:
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= (q << 1) & 0xFF
        q ^= (q << 2) & 0xFF
        q ^= (q << 4) & 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ _rotl8(q, 1) ^ _rotl8(q, 2) ^ _rotl8(q, 3) ^ _rotl8(q, 4)
        sbox[p] = (x ^ 0x63) & 0xFF
        if p == 1:
            break
    sbox[0] = 0x63
    inverse = [0] * 256
    for i, v in enumerate(sbox):
        inverse[v] = i
    return bytes(sbox), bytes(inverse)


def _rotl8(x: int, shift: int) -> int:
    """Rotate the byte ``x`` left by ``shift`` bits."""
    return ((x << shift) | (x >> (8 - shift))) & 0xFF


_SBOX, _INV_SBOX = _build_sbox()


def _xtime(a: int) -> int:
    """Multiply ``a`` by x in GF(2^8)."""
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else a << 1


def _mul(a: int, b: int) -> int:
    """Multiply ``a`` and ``b`` in GF(2^8)."""
    result = 0
    while b:
        if b & 1:
            result ^= a
        a = _xtime(a)
        b >>= 1
    return result


def _expand_key(key: bytes) -> list:
    """Return the round keys (a list of 16-byte lists) for ``key``."""
    nk = len(key) // 4
    rounds = nk + 6
    words = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    rcon = 1
    for i in range(nk, 4 * (rounds + 1)):
        word = list(words[i - 1])
        if i % nk == 0:
            word = word[1:] + word[:1]
            word = [_SBOX[b] for b in word]
            word[0] ^= rcon
            rcon = _xtime(rcon)
        elif nk > 6 and i % nk == 4:
            word = [_SBOX[b] for b in word]
        words.append([a ^ b for a, b in zip(words[i - nk], word)])
    return [sum(words[4 * r:4 * r + 4], []) for r in range(rounds + 1)]


def _encrypt_block(round_keys: list, block: bytes) -> bytes:
    """Encrypt one 16-byte block."""
    state = [b ^ k for b, k in zip(block, round_keys[0])]
    for rnd in range(1, len(round_keys)):
        state = [_SBOX[b] for b in state]
        state = [state[(i + 4 * (i % 4)) % 16] for i in range(16)]  # ShiftRows
        if rnd != len(round_keys) - 1:
            mixed = []
            for c in range(4):
                a = state[4 * c:4 * c + 4]
                mixed += [
                    _mul(a[0], 2) ^ _mul(a[1], 3) ^ a[2] ^ a[3],
                    a[0] ^ _mul(a[1], 2) ^ _mul(a[2], 3) ^ a[3],
                    a[0] ^ a[1] ^ _mul(a[2], 2) ^ _mul(a[3], 3),
                    _mul(a[0], 3) ^ a[1] ^ a[2] ^ _mul(a[3], 2),
                ]
            state = mixed
        state = [b ^ k for b, k in zip(state, round_keys[rnd])]
    return bytes(state)


def _decrypt_block(round_keys: list, block: bytes) -> bytes:
    """Decrypt one 16-byte block."""
    state = [b ^ k for b, k in zip(block, round_keys[-1])]
    for rnd in range(len(round_keys) - 2, -1, -1):
        state = [state[(i - 4 * (i % 4)) % 16] for i in range(16)]  # InvShiftRows
        state = [_INV_SBOX[b] for b in state]
        state = [b ^ k for b, k in zip(state, round_keys[rnd])]
        if rnd != 0:
            mixed = []
            for c in range(4):
                a = state[4 * c:4 * c + 4]
                mixed += [
                    _mul(a[0], 14) ^ _mul(a[1], 11) ^ _mul(a[2], 13) ^ _mul(a[3], 9),
                    _mul(a[0], 9) ^ _mul(a[1], 14) ^ _mul(a[2], 11) ^ _mul(a[3], 13),
                    _mul(a[0], 13) ^ _mul(a[1], 9) ^ _mul(a[2], 14) ^ _mul(a[3], 11),
                    _mul(a[0], 11) ^ _mul(a[1], 13) ^ _mul(a[2], 9) ^ _mul(a[3], 14),
                ]
            state = mixed
    return bytes(state)


class aes:
    """An AES cipher object (lower-case, as in MicroPython).

    After the first ``encrypt()`` or ``decrypt()`` the object can only be used
    for that direction, as documented.
    """

    def __init__(self, key, mode: int, IV=None) -> None:
        """Create a cipher.

        Args:
            key: 16, 24 or 32 bytes of key.
            mode: ``1`` ECB, ``2`` CBC or ``6`` CTR.
            IV: Initialisation vector (CBC) or initial counter block (CTR).

        Raises:
            ValueError: For an unsupported key size or mode, or a missing/bad IV.
        """
        key = bytes(key)
        if len(key) not in (16, 24, 32):
            raise ValueError("key must be 16, 24 or 32 bytes")
        if mode not in (MODE_ECB, MODE_CBC, MODE_CTR):
            raise ValueError("unsupported mode")
        if mode != MODE_ECB:
            if IV is None or len(bytes(IV)) != 16:
                raise ValueError("IV must be 16 bytes")
        self._keys = _expand_key(key)
        self._mode = mode
        self._iv = bytearray(IV) if IV is not None else None
        self._direction = None

    def _use(self, direction: str) -> None:
        """Lock the object to ``direction`` on first use."""
        if self._direction not in (None, direction):
            raise ValueError("cipher object cannot switch between encrypt and decrypt")
        self._direction = direction

    def _crypt(self, data: bytes, decrypt: bool) -> bytes:
        """Encrypt or decrypt ``data`` according to the mode."""
        if self._mode == MODE_CTR:
            out = bytearray()
            for offset in range(0, len(data), 16):
                keystream = _encrypt_block(self._keys, bytes(self._iv))
                chunk = data[offset:offset + 16]
                out += bytes(a ^ b for a, b in zip(chunk, keystream))
                counter = (int.from_bytes(self._iv, "big") + 1) % (1 << 128)
                self._iv = bytearray(counter.to_bytes(16, "big"))
            return bytes(out)
        if len(data) % 16:
            raise ValueError("input length must be a multiple of 16")
        out = bytearray()
        for offset in range(0, len(data), 16):
            block = data[offset:offset + 16]
            if self._mode == MODE_ECB:
                out += (_decrypt_block if decrypt else _encrypt_block)(self._keys, block)
            elif decrypt:
                plain = _decrypt_block(self._keys, block)
                out += bytes(a ^ b for a, b in zip(plain, self._iv))
                self._iv = bytearray(block)
            else:
                mixed = bytes(a ^ b for a, b in zip(block, self._iv))
                cipher = _encrypt_block(self._keys, mixed)
                out += cipher
                self._iv = bytearray(cipher)
        return bytes(out)

    def _run(self, in_buf, out_buf, decrypt: bool):
        """Common body of :meth:`encrypt` and :meth:`decrypt`."""
        self._use("decrypt" if decrypt else "encrypt")
        result = self._crypt(bytes(in_buf), decrypt)
        if out_buf is None:
            return result
        memoryview(out_buf).cast("B")[:len(result)] = result
        return out_buf

    def encrypt(self, in_buf, out_buf=None):
        """Encrypt ``in_buf``; return bytes, or fill ``out_buf`` (may be ``in_buf``)."""
        return self._run(in_buf, out_buf, False)

    def decrypt(self, in_buf, out_buf=None):
        """Decrypt ``in_buf``; return bytes, or fill ``out_buf`` (may be ``in_buf``)."""
        return self._run(in_buf, out_buf, True)
