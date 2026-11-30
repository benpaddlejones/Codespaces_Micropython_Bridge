"""MicroPython `rp2` module emulator for RP2040-specific features.

This module provides mock implementations of RP2040/Pico-specific
functionality including PIO (Programmable I/O) and state machines.

Compatible with: MicroPython v1.29 (RP2040/RP2350 Raspberry Pi Pico)
Last API audit: November 2026

See: https://docs.micropython.org/en/latest/library/rp2.html
"""

import state

# PIO state machine constants
PIO0_BASE = 0x50200000
PIO1_BASE = 0x50300000


class PIOASMError(Exception):
    """Raised by :func:`asm_pio` / :func:`asm_pio_encode` on an assembly error."""


class _Tok(int):
    """A named PIO operand (``pins``, ``x``, ``block`` ...) that is also an int.

    The numeric value is only used when the token is passed where a plain
    integer is accepted; the assembler resolves tokens by *name* because
    the same name encodes differently in different instructions.
    """

    def __new__(cls, name: str, value: int = 0):
        """Create the token ``name`` with default encoding ``value``."""
        tok = super().__new__(cls, value)
        tok.name = name
        return tok


class _Mod:
    """A ``mov`` source wrapped in ``invert()`` or ``reverse()``."""

    def __init__(self, op: int, src) -> None:
        """Remember the operation (1 invert, 2 reverse) and the wrapped source."""
        self.op = op
        self.src = src


# Per-instruction operand encodings (RP2040 datasheet section 3.4).
_JMP_COND = {"not_x": 1, "not_y": 3, "x_dec": 2, "y_dec": 4, "x_not_y": 5,
             "pin": 6, "not_osre": 7}
_WAIT_SRC = {"gpio": 0, "pin": 1, "irq": 2}
_IN_SRC = {"pins": 0, "x": 1, "y": 2, "null": 3, "isr": 6, "osr": 7}
_OUT_DEST = {"pins": 0, "x": 1, "y": 2, "null": 3, "pindirs": 4, "pc": 5,
             "isr": 6, "exec": 7}
_MOV_DEST = {"pins": 0, "x": 1, "y": 2, "exec": 4, "pc": 5, "isr": 6, "osr": 7}
_MOV_SRC = {"pins": 0, "x": 1, "y": 2, "null": 3, "status": 5, "isr": 6, "osr": 7}
_SET_DEST = {"pins": 0, "x": 1, "y": 2, "pindirs": 4}


def _operand(value, table, what):
    """Resolve an operand (token or plain int) to its field value.

    Args:
        value: A :class:`_Tok` or an integer.
        table: Name-to-value map for this operand in this instruction.
        what: Operand description used in error messages.

    Returns:
        int: The encoded field value.

    Raises:
        PIOASMError: If a named token is not valid for this instruction.
    """
    if isinstance(value, _Tok):
        if value.name not in table:
            raise PIOASMError("{} cannot be {}".format(what, value.name))
        return table[value.name]
    if isinstance(value, int):
        return value
    raise PIOASMError("bad {}: {!r}".format(what, value))


class PIOProgram:
    """An assembled PIO program (what ``@asm_pio`` returns).

    Behaves like a read-only sequence of its 16-bit instruction words.
    """

    def __init__(self, words, wrap_target, wrap, labels, options, sideset_count) -> None:
        """Store the assembled words and their metadata."""
        self.instructions = list(words)
        self.wrap_target = wrap_target
        self.wrap = wrap
        self.labels = dict(labels)
        self.options = dict(options)
        self.sideset_count = sideset_count

    def __len__(self) -> int:
        """Return the number of instructions."""
        return len(self.instructions)

    def __iter__(self):
        """Iterate over the instruction words."""
        return iter(self.instructions)

    def __getitem__(self, index):
        """Return instruction word(s) at ``index``."""
        return self.instructions[index]


class _Instr:
    """Handle for the instruction just emitted; supports ``.side()``/``.delay()``/``[]``."""

    def __init__(self, emit, index: int) -> None:
        """Bind to instruction ``index`` of emitter ``emit``."""
        self._emit = emit
        self._index = index

    def side(self, value: int) -> "_Instr":
        """Set the side-set value of this instruction."""
        self._emit.set_side(self._index, value)
        return self

    def delay(self, value: int) -> "_Instr":
        """Add ``value`` delay cycles after this instruction."""
        self._emit.set_delay(self._index, value)
        return self

    def __getitem__(self, value: int) -> "_Instr":
        """``instr[n]`` is shorthand for ``instr.delay(n)``."""
        return self.delay(value)


class PIOASMEmit:
    """Two-pass PIO assembler driven by the ``@asm_pio`` decorator.

    Pass 1 collects label addresses; pass 2 emits final words.
    """

    def __init__(self, *, sideset_count: int = 0, sideset_opt: bool = False,
                 side_pindir: bool = False, **options) -> None:
        """Create an assembler.

        Args:
            sideset_count: Number of side-set pins (bits in the side field).
            sideset_opt: Whether side-set is optional (adds an enable bit).
            side_pindir: Side-set drives pin directions instead of values.
            **options: The remaining ``asm_pio`` options, kept on the program.
        """
        self.sideset_count = sideset_count
        self.sideset_opt = sideset_opt
        self.side_pindir = side_pindir
        self.options = options
        self.words = []
        self.labels = {}
        self.wrap_target_index = 0
        self.wrap_index = None
        self.pass_ = 0

    def start_pass(self, pass_: int) -> None:
        """Begin pass 0 (labels) or 1 (final words)."""
        self.pass_ = pass_
        self.words = []
        self.wrap_index = None
        self.wrap_target_index = 0

    # -- directives ---------------------------------------------------------
    def wrap_target(self) -> None:
        """Mark where execution continues after wrapping."""
        self.wrap_target_index = len(self.words)

    def wrap(self) -> None:
        """Mark the last instruction before wrapping."""
        self.wrap_index = len(self.words) - 1

    def label(self, name) -> None:
        """Define ``name`` at the current instruction address."""
        if self.pass_ == 0:
            if name in self.labels:
                raise PIOASMError("duplicate label {!r}".format(name))
            self.labels[name] = len(self.words)

    def word(self, instr: int, label=None) -> _Instr:
        """Insert a raw 16-bit word, OR-ing in a label address if given."""
        value = instr | (self._resolve(label) if label is not None else 0)
        return self._emit(value)

    # -- helpers ------------------------------------------------------------
    def _resolve(self, label) -> int:
        """Return the address of ``label`` (0 during the first pass)."""
        if isinstance(label, int) and not isinstance(label, _Tok):
            return label
        if self.pass_ == 0:
            return 0
        if label not in self.labels:
            raise PIOASMError("unknown label {!r}".format(label))
        return self.labels[label]

    def _emit(self, value: int) -> _Instr:
        """Append an encoded word and return its modifier handle."""
        if len(self.words) >= 32:
            raise PIOASMError("program too large (32 instructions maximum)")
        self.words.append(value & 0xFFFF)
        return _Instr(self, len(self.words) - 1)

    def set_delay(self, index: int, value: int) -> None:
        """OR a delay of ``value`` cycles into word ``index``."""
        bits = 5 - self.sideset_count - (1 if self.sideset_opt else 0)
        if not 0 <= value < (1 << bits):
            raise PIOASMError("delay {} out of range (max {})".format(value, (1 << bits) - 1))
        self.words[index] |= value << 8

    def set_side(self, index: int, value: int) -> None:
        """OR side-set ``value`` into word ``index``."""
        count = self.sideset_count
        if count == 0:
            raise PIOASMError("sideset_init is needed to use .side()")
        if not 0 <= value < (1 << count):
            raise PIOASMError("side value {} out of range".format(value))
        shift = 13 - count - (1 if self.sideset_opt else 0)
        word = value << shift
        if self.sideset_opt:
            word |= 1 << 12
        self.words[index] |= word

    # -- instructions -------------------------------------------------------
    def jmp(self, cond, label=None) -> _Instr:
        """``jmp(label)`` or ``jmp(cond, label)``."""
        if label is None:
            cond, label = None, cond
        code = _operand(cond, _JMP_COND, "jmp condition") if cond is not None else 0
        return self._emit(0x0000 | code << 5 | self._resolve(label) & 0x1F)

    def wait(self, polarity: int, src, index: int) -> _Instr:
        """Wait for ``polarity`` on a gpio, pin or irq line."""
        if src == _IRQ_FUNC_MARK[0]:
            code = 2
        else:
            code = _operand(src, _WAIT_SRC, "wait source")
        return self._emit(0x2000 | (polarity & 1) << 7 | code << 5 | index & 0x1F)

    def in_(self, src, bit_count: int) -> _Instr:
        """Shift ``bit_count`` bits from ``src`` into the ISR."""
        return self._emit(0x4000 | _operand(src, _IN_SRC, "in source") << 5 | bit_count & 0x1F)

    def out(self, dest, bit_count: int) -> _Instr:
        """Shift ``bit_count`` bits from the OSR to ``dest``."""
        return self._emit(0x6000 | _operand(dest, _OUT_DEST, "out dest") << 5 | bit_count & 0x1F)

    def push(self, *flags) -> _Instr:
        """Push the ISR to the RX FIFO (``iffull``, ``block``/``noblock``)."""
        word, block = 0x8000, True
        for flag in flags:
            name = getattr(flag, "name", None)
            if name == "iffull":
                word |= 0x40
            elif name == "noblock":
                block = False
            elif name != "block":
                raise PIOASMError("bad push argument")
        return self._emit(word | (0x20 if block else 0))

    def pull(self, *flags) -> _Instr:
        """Pull from the TX FIFO into the OSR (``ifempty``, ``block``/``noblock``)."""
        word, block = 0x8080, True
        for flag in flags:
            name = getattr(flag, "name", None)
            if name == "ifempty":
                word |= 0x40
            elif name == "noblock":
                block = False
            elif name != "block":
                raise PIOASMError("bad pull argument")
        return self._emit(word | (0x20 if block else 0))

    def mov(self, dest, src) -> _Instr:
        """Move ``src`` (optionally ``invert()``/``reverse()``) into ``dest``."""
        op = 0
        if isinstance(src, _Mod):
            op, src = src.op, src.src
        return self._emit(0xA000 | _operand(dest, _MOV_DEST, "mov dest") << 5
                          | op << 3 | _operand(src, _MOV_SRC, "mov source"))

    def irq(self, mode_or_index, index=None) -> _Instr:
        """``irq(index)`` or ``irq(mode, index)`` with ``block``/``clear``."""
        mode = 0
        if index is None:
            index = mode_or_index
        else:
            name = getattr(mode_or_index, "name", None)
            if name == "block":
                mode = 0x20
            elif name == "clear":
                mode = 0x40
            else:
                raise PIOASMError("bad irq mode")
        return self._emit(0xC000 | mode | int(index) & 0x1F)

    def set(self, dest, data: int) -> _Instr:
        """Set ``dest`` to the 5-bit value ``data``."""
        if not 0 <= data <= 31:
            raise PIOASMError("set data must be 0-31")
        return self._emit(0xE000 | _operand(dest, _SET_DEST, "set dest") << 5 | data)

    def nop(self) -> _Instr:
        """No operation: assembles to ``mov(y, y)``."""
        return self.mov(_TOKENS["y"], _TOKENS["y"])


# ``irq`` is both an instruction and a ``wait`` source; this one-element list
# holds the namespace's ``irq`` function so ``wait(1, irq, 0)`` can recognise it.
_IRQ_FUNC_MARK = [None]

_TOKENS = {name: _Tok(name, value) for name, value in {
    "pins": 0, "x": 1, "y": 2, "null": 3, "pindirs": 4, "pc": 5, "isr": 6, "osr": 7,
    "status": 5, "exec": 4, "gpio": 0, "pin": 1,
    "not_x": 1, "x_dec": 2, "not_y": 3, "y_dec": 4, "x_not_y": 5, "not_osre": 7,
    "block": 0, "noblock": 0, "iffull": 0, "ifempty": 0, "clear": 0,
}.items()}


def _namespace(emit: PIOASMEmit) -> dict:
    """Build the names a PIO program body may use, bound to ``emit``.

    Args:
        emit: The assembler the instruction functions should append to.

    Returns:
        dict: Name to function/token mapping used as the program's globals.
    """
    ns = dict(_TOKENS)
    ns.update({
        "wrap_target": emit.wrap_target, "wrap": emit.wrap, "label": emit.label,
        "word": emit.word, "jmp": emit.jmp, "wait": emit.wait, "in_": emit.in_,
        "out": emit.out, "push": emit.push, "pull": emit.pull, "mov": emit.mov,
        "irq": emit.irq, "set": emit.set, "nop": emit.nop,
        "invert": lambda src: _Mod(1, src),
        "reverse": lambda src: _Mod(2, src),
        "rel": lambda n: n | 0x10,
    })
    _IRQ_FUNC_MARK[0] = emit.irq
    return ns


def _sideset_count(sideset_init) -> int:
    """Return how many side-set pins ``sideset_init`` describes."""
    if sideset_init is None:
        return 0
    return len(sideset_init) if isinstance(sideset_init, (tuple, list)) else 1


def asm_pio(*, out_init=None, set_init=None, sideset_init=None,
            side_pindir: bool = False, in_shiftdir=0, out_shiftdir=0,
            autopush: bool = False, autopull: bool = False,
            push_thresh: int = 32, pull_thresh: int = 32, fifo_join=0):
    """Decorator that assembles a PIO program written in Python.

    The function body uses the PIO instruction names (``set``, ``jmp``,
    ``wait``, ``in_``, ``out``, ``push``, ``pull``, ``mov``, ``irq``, ``nop``,
    ``label``, ``wrap_target``, ``wrap``, ``word``) and operand names
    (``pins``, ``x``, ``y``, ...). The decorated name becomes a
    :class:`PIOProgram`, which behaves like a sequence of 16-bit words.

    Args:
        out_init: Initial state of the pins used by ``out()``.
        set_init: Initial state of the pins used by ``set()`` (at most 5).
        sideset_init: Initial state of the side-set pins (at most 5).
        side_pindir: Side-set drives pin directions instead of values.
        in_shiftdir: Default ISR shift direction.
        out_shiftdir: Default OSR shift direction.
        autopush: Enable auto-push.
        autopull: Enable auto-pull.
        push_thresh: Auto-push threshold in bits.
        pull_thresh: Auto-pull threshold in bits.
        fifo_join: ``PIO.JOIN_NONE``, ``JOIN_RX`` or ``JOIN_TX``.

    Returns:
        callable: Decorator returning the assembled :class:`PIOProgram`.
    """
    import types

    options = dict(
        out_init=out_init, set_init=set_init, sideset_init=sideset_init,
        side_pindir=side_pindir, in_shiftdir=in_shiftdir, out_shiftdir=out_shiftdir,
        autopush=autopush, autopull=autopull, push_thresh=push_thresh,
        pull_thresh=pull_thresh, fifo_join=fifo_join,
    )
    count = _sideset_count(sideset_init)
    if count > 5 or _sideset_count(set_init) > 5:
        raise PIOASMError("at most 5 side-set / set pins")

    def decorator(func):
        """Assemble ``func`` and return its :class:`PIOProgram`."""
        emit = PIOASMEmit(sideset_count=count, **options)
        namespace = dict(func.__globals__)
        namespace.update(_namespace(emit))
        body = types.FunctionType(func.__code__, namespace, func.__name__,
                                  func.__defaults__, func.__closure__)
        for pass_ in (0, 1):
            emit.start_pass(pass_)
            body()
        wrap = emit.wrap_index if emit.wrap_index is not None else len(emit.words) - 1
        return PIOProgram(emit.words, emit.wrap_target_index, wrap,
                          emit.labels, options, count)
    return decorator


def asm_pio_encode(instr: str, sideset_count: int, sideset_opt: bool = False) -> int:
    """Assemble a single PIO instruction given as a string.

    Args:
        instr: Instruction text, e.g. ``"set(0, 1)"``.
        sideset_count: Number of side-set bits in use.
        sideset_opt: Whether side-set is optional.

    Returns:
        int: The 16-bit instruction word.

    Raises:
        PIOASMError: If the instruction cannot be assembled.
    """
    emit = PIOASMEmit(sideset_count=sideset_count, sideset_opt=sideset_opt)
    emit.start_pass(1)
    try:
        eval(instr, {"__builtins__": {}}, _namespace(emit))
    except PIOASMError:
        raise
    except Exception as exc:  # noqa: BLE001 - normalise to the documented error
        raise PIOASMError(str(exc)) from exc
    if len(emit.words) != 1:
        raise PIOASMError("expected exactly one instruction")
    return emit.words[0]


class StateMachine:
    """PIO state machine.

    The emulator assembles and records programs and models the FIFOs, but
    does not execute PIO instructions, so pins are not driven by programs and
    ``get()`` on an empty RX FIFO returns 0 instead of blocking.
    """

    def __init__(self, id: int, program=None, *args, **kwargs) -> None:
        """Create state machine ``id`` (0-7), optionally running ``program``.

        Args:
            id: State machine number, 0-7.
            program: Optional :class:`PIOProgram` passed to :meth:`init`.
            *args: Further positional arguments for :meth:`init`.
            **kwargs: Keyword arguments for :meth:`init`.
        """
        if not 0 <= id <= 7:
            raise ValueError("StateMachine id must be 0-7")
        self.id = id
        self.prog = None
        self.freq = -1
        self.kwargs = {}
        self._active = False
        self._tx = []
        self._rx = []
        self.sent = []
        self._irq_handler = None
        state.emit_event("pio_sm_init", {"id": id, "freq": self.freq})
        if program is not None:
            self.init(program, *args, **kwargs)

    def init(self, program, freq: int = -1, *, in_base=None, out_base=None,
             set_base=None, jmp_pin=None, sideset_base=None, in_shiftdir=None,
             out_shiftdir=None, push_thresh=None, pull_thresh=None) -> None:
        """Configure the state machine to run ``program``.

        The program is added to this PIO block's instruction memory (reusing
        its offset when already present).

        Args:
            program: Assembled :class:`PIOProgram`.
            freq: Clock in Hz (default: the system clock).
            in_base: First pin for ``in()``.
            out_base: First pin for ``out()``.
            set_base: First pin for ``set()``.
            jmp_pin: Pin tested by ``jmp(pin, ...)``.
            sideset_base: First side-set pin.
            in_shiftdir: ISR shift direction.
            out_shiftdir: OSR shift direction.
            push_thresh: Auto/conditional push threshold in bits.
            pull_thresh: Auto/conditional pull threshold in bits.

        Raises:
            OSError: ``ENOMEM`` if the PIO block's instruction memory is full.
        """
        import machine

        pio = PIO._instance(self.id // 4)
        # Anything that is not an assembled program (for example a placeholder
        # function) is accepted as an empty program.
        self.offset = pio.add_program(program) if hasattr(program, "__len__") else 0
        self.prog = program
        self.freq = machine.freq() if freq == -1 else freq
        self.kwargs = dict(
            in_base=in_base, out_base=out_base, set_base=set_base, jmp_pin=jmp_pin,
            sideset_base=sideset_base, in_shiftdir=in_shiftdir,
            out_shiftdir=out_shiftdir, push_thresh=push_thresh, pull_thresh=pull_thresh,
        )
        state.emit_event("pio_sm_init", {"id": self.id, "freq": self.freq})

    def active(self, value: int = None):
        """Activate or deactivate the state machine, or query its state."""
        if value is not None:
            self._active = bool(value)
            state.emit_event("pio_sm_active", {"id": self.id, "active": self._active})
        return int(self._active)

    def restart(self) -> None:
        """Restart the state machine (clears its FIFOs)."""
        self._tx.clear()
        self._rx.clear()
        state.emit_event("pio_sm_restart", {"id": self.id})

    def exec(self, instr) -> None:
        """Execute a single instruction (an int word or a string like ``"set(x, 1)"``)."""
        if isinstance(instr, str):
            instr = asm_pio_encode(instr, 0)
        state.emit_event("pio_sm_exec", {"id": self.id, "instr": instr})

    def get(self, buf=None, shift: int = 0):
        """Pop one word from the RX FIFO (0 when empty), or fill ``buf``."""
        if buf is None:
            value = self._rx.pop(0) if self._rx else 0
            return value >> shift if shift else value
        view = memoryview(buf).cast("B")
        width = memoryview(buf).itemsize
        for offset in range(0, len(view) - width + 1, width):
            value = self._rx.pop(0) if self._rx else 0
            view[offset:offset + width] = (
                (value >> shift if shift else value) & ((1 << (8 * width)) - 1)
            ).to_bytes(width, "little")
        return None

    def put(self, value, shift: int = 0) -> None:
        """Push a word (or every item of a buffer) onto the TX FIFO.

        No PIO program runs in the emulator to drain the FIFO, so words are
        treated as consumed immediately: they are recorded in ``self.sent``
        and ``tx_fifo()`` stays 0 (instead of filling up and blocking).
        """
        items = [value] if isinstance(value, int) else list(value)
        for item in items:
            self.sent.append((item << shift) & 0xFFFFFFFF)
        state.emit_event("pio_sm_put", {"id": self.id, "value": items[0] if items else 0})

    def tx_fifo(self) -> int:
        """Return the number of words in the TX FIFO (always 0, see :meth:`put`)."""
        return len(self._tx)

    def rx_fifo(self) -> int:
        """Return the number of words in the RX FIFO."""
        return len(self._rx)

    def irq(self, handler=None, trigger: int = 0 | 1, hard: bool = False):
        """Set the handler for state-machine IRQs (stored; never fired)."""
        self._irq_handler = handler
        return None


class PIO:
    """PIO peripheral block (two exist on rp2: ``PIO(0)`` and ``PIO(1)``)."""

    IN_LOW = 0
    IN_HIGH = 1
    OUT_LOW = 0
    OUT_HIGH = 1
    SHIFT_LEFT = 0
    SHIFT_RIGHT = 1
    JOIN_NONE = 0
    JOIN_TX = 1
    JOIN_RX = 2
    IRQ_SM0 = 0x100
    IRQ_SM1 = 0x200
    IRQ_SM2 = 0x400
    IRQ_SM3 = 0x800

    _instances: dict = {}

    @classmethod
    def _instance(cls, id: int) -> "PIO":
        """Return the shared PIO object for block ``id``."""
        if id not in cls._instances:
            cls._instances[id] = cls(id)
        return cls._instances[id]

    def __new__(cls, id: int = 0):
        """Return the existing object for block ``id`` (PIO blocks are singletons)."""
        if id not in (0, 1):
            raise ValueError("PIO id must be 0 or 1")
        inst = cls._instances.get(id)
        if inst is None:
            inst = super().__new__(cls)
            inst._initialised = False
            cls._instances[id] = inst
        return inst

    def __init__(self, id: int = 0) -> None:
        """Create (or fetch) PIO block ``id``.

        Args:
            id: PIO block ID (0 or 1).
        """
        if self._initialised:
            return
        self._initialised = True
        self.id = id
        self._programs = []  # (program, offset)
        self._gpio_base = 0
        self._irq_handler = None
        state.emit_event("pio_init", {"id": id})

    def gpio_base(self, base=None) -> int:
        """Query or set the GPIO base (0 or 16), before any program is added.

        Args:
            base: ``0`` or ``16`` (or the matching pin), or None to query.

        Returns:
            int: The current GPIO base.

        Raises:
            ValueError: If ``base`` is not 0 or 16, or programs already exist.
        """
        if base is not None:
            base = getattr(base, "_id", base)
            base = int(base)
            if base not in (0, 16):
                raise ValueError("gpio_base must be 0 or 16")
            if self._programs:
                raise ValueError("gpio_base must be set before programs are added")
            self._gpio_base = base
        return self._gpio_base

    def add_program(self, program) -> int:
        """Add ``program`` to the 32-word instruction memory.

        Args:
            program: An assembled :class:`PIOProgram`.

        Returns:
            int: The offset the program was loaded at (reused if already added).

        Raises:
            OSError: ``ENOMEM`` if there is not enough instruction memory.
        """
        for existing, offset in self._programs:
            if existing is program:
                return offset
        offset = sum(len(p) for p, _ in self._programs)
        if offset + len(program) > 32:
            raise OSError(12, "ENOMEM")
        self._programs.append((program, offset))
        return offset

    def remove_program(self, prog=None) -> None:
        """Remove ``prog`` (or every program) from instruction memory."""
        if prog is None:
            self._programs.clear()
        else:
            self._programs = [(p, o) for p, o in self._programs if p is not prog]

    def state_machine(self, id: int, prog=None, *args, **kwargs) -> StateMachine:
        """Return state machine ``id`` (0-3) of this PIO block.

        Args:
            id: State machine index within the block (0-3).
            prog: Optional program passed to ``StateMachine.init``.
            *args: Further ``init`` positional arguments.
            **kwargs: ``init`` keyword arguments (``in_base``, ``out_base``...).
        """
        return StateMachine(self.id * 4 + id, prog, *args, **kwargs)

    def irq(self, handler=None, trigger: int = 0, hard: bool = False):
        """Set the handler for PIO block IRQs (stored; never fired)."""
        self._irq_handler = handler
        return None


# Flash storage
class Flash:
    """Mock internal flash storage."""

    _FLASH_SIZE = 2 * 1024 * 1024  # 2MB

    def __init__(self):
        """Create a Flash storage object (2 MB simulated)."""
        self.__data = None  # Lazy allocation

    @property
    def _data(self):
        """Lazily allocate and return the backing bytearray for flash storage."""
        if self.__data is None:
            self.__data = bytearray(self._FLASH_SIZE)
        return self.__data
    
    def readblocks(self, block_num: int, buf, offset: int = 0):
        """Read blocks from flash into a buffer.

        Args:
            block_num: Starting block number (4096 bytes per block).
            buf: Buffer to read into.
            offset: Byte offset within the starting block.
        """
        start = block_num * 4096 + offset
        buf[:] = self._data[start:start + len(buf)]
    
    def writeblocks(self, block_num: int, buf, offset: int = 0):
        """Write blocks to flash from a buffer.

        Args:
            block_num: Starting block number (4096 bytes per block).
            buf: Data to write.
            offset: Byte offset within the starting block.
        """
        start = block_num * 4096 + offset
        self._data[start:start + len(buf)] = buf
    
    def ioctl(self, op: int, arg: int = 0):
        """Block device control operations.

        Args:
            op: Operation code (4=block count, 5=block size).
            arg: Operation argument.

        Returns:
            int: Result of the operation.
        """
        if op == 4:  # Block count
            return len(self._data) // 4096
        if op == 5:  # Block size
            return 4096
        return 0


# DMA
class DMA:
    """A claimed DMA channel (12 on RP2040).

    ``config(trigger=True)`` / ``active(1)`` performs the whole transfer
    immediately between buffer-protocol objects, then fires the IRQ handler.
    Integer (raw address) endpoints cannot be dereferenced on the host, so
    transfers involving them only update the registers.
    """

    _NUM_CHANNELS = 12
    _claimed: set = set()

    # CTRL register layout (RP2040 datasheet, CH0_CTRL_TRIG).
    _FIELDS = {
        "enable": (0, 1), "high_pri": (1, 1), "size": (2, 2), "inc_read": (4, 1),
        "inc_write": (5, 1), "ring_size": (6, 4), "ring_sel": (10, 1),
        "chain_to": (11, 4), "treq_sel": (15, 6), "irq_quiet": (21, 1),
        "bswap": (22, 1), "sniff_en": (23, 1), "write_err": (29, 1),
        "read_err": (30, 1),
    }

    def __init__(self) -> None:
        """Claim a free DMA channel.

        Raises:
            ValueError: If every channel is already claimed.
        """
        free = [c for c in range(self._NUM_CHANNELS) if c not in self._claimed]
        if not free:
            raise ValueError("no free channels")
        self.channel = free[0]
        self._claimed.add(self.channel)
        self._closed = False
        self._read = 0
        self._write = 0
        self._read_obj = None
        self._write_obj = None
        self._count = 0
        self._busy = False
        self._handler = None
        self.registers = [0] * 16
        self._ctrl = self.pack_ctrl()
        state.emit_event("dma_init", {"channel": self.channel})

    # -- control register ---------------------------------------------------
    def pack_ctrl(self, default=None, **kwargs) -> int:
        """Pack keyword fields into a control-register value.

        Args:
            default: Register value to take unspecified fields from; by
                default a value suitable for this channel is used.
            **kwargs: Fields from :meth:`unpack_ctrl` (``enable``, ``size`` ...).

        Returns:
            int: The packed register value.

        Raises:
            ValueError: For an unknown field name.
        """
        if default is None:
            value = 0
            defaults = {"enable": 1, "size": 2, "inc_read": 1, "inc_write": 1,
                        "chain_to": getattr(self, "channel", 0), "treq_sel": 0x3F,
                        "irq_quiet": 1}
        else:
            value, defaults = default, {}
            for name, (shift, width) in self._FIELDS.items():
                defaults[name] = (default >> shift) & ((1 << width) - 1)
        defaults.update({k: v for k, v in kwargs.items() if k not in ("busy", "ahb_err")})
        value = 0
        for name, field in defaults.items():
            if name not in self._FIELDS:
                raise ValueError("unknown ctrl field: {}".format(name))
            shift, width = self._FIELDS[name]
            if isinstance(field, DMATimer):
                field = int(field)
            value |= (int(field) & ((1 << width) - 1)) << shift
        return value

    def unpack_ctrl(self, value: int) -> dict:
        """Unpack a control-register value into a field dictionary.

        Includes the read-only ``busy`` and ``ahb_err`` flags.
        """
        fields = {}
        for name, (shift, width) in self._FIELDS.items():
            raw = (value >> shift) & ((1 << width) - 1)
            fields[name] = bool(raw) if width == 1 else raw
        fields["busy"] = bool((value >> 24) & 1)
        fields["ahb_err"] = bool(fields["write_err"] or fields["read_err"])
        return fields

    # -- registers as attributes ---------------------------------------------
    @staticmethod
    def _address(obj) -> int:
        """Return a stable fake address for a buffer object."""
        return obj if isinstance(obj, int) else id(obj)

    @property
    def read(self) -> int:
        """Address the next transfer will read from."""
        return self._read

    @read.setter
    def read(self, value) -> None:
        """Set the read address from an int or a buffer-protocol object."""
        self._read_obj = None if isinstance(value, int) else value
        self._read = self._address(value)

    @property
    def write(self) -> int:
        """Address the next transfer will write to."""
        return self._write

    @write.setter
    def write(self, value) -> None:
        """Set the write address from an int or a buffer-protocol object."""
        self._write_obj = None if isinstance(value, int) else value
        self._write = self._address(value)

    @property
    def count(self) -> int:
        """Transfers remaining in the current sequence."""
        return self._count if self._busy else 0

    @count.setter
    def count(self, value: int) -> None:
        """Set the transfer count for the next sequence."""
        self._pending_count = value
        self._count = value

    @property
    def ctrl(self) -> int:
        """The channel control register."""
        return self._ctrl | (1 << 24 if self._busy else 0)

    @ctrl.setter
    def ctrl(self, value: int) -> None:
        """Set the control register."""
        self._ctrl = value & ~(1 << 24)

    # -- operations ---------------------------------------------------------
    def config(self, read=None, write=None, count=None, ctrl=None, trigger: bool = False) -> None:
        """Set the registers and optionally start the transfer.

        Args:
            read: Read address or buffer-protocol object.
            write: Write address or buffer-protocol object.
            count: Number of bus transfers (not bytes).
            ctrl: Control register value, usually from :meth:`pack_ctrl`.
            trigger: Start the transfer immediately.
        """
        self._check_open()
        if read is not None:
            self.read = read
        if write is not None:
            self.write = write
        if count is not None:
            self.count = count
        if ctrl is not None:
            self.ctrl = ctrl
        if trigger:
            self._run()

    def active(self, value=None) -> int:
        """Start the channel with ``active(1)``; query with ``active()``."""
        self._check_open()
        if value:
            self._run()
        return int(self._busy)

    def irq(self, handler=None, hard: bool = False):
        """Set the handler called when a transfer sequence completes."""
        self._check_open()
        self._handler = handler
        return None

    def close(self) -> None:
        """Release the channel; the object cannot be used afterwards."""
        if not self._closed:
            self._claimed.discard(self.channel)
            self._closed = True
            self._handler = None

    def _check_open(self) -> None:
        """Raise if the channel has been closed."""
        if self._closed:
            raise ValueError("DMA channel closed")

    def _run(self) -> None:
        """Perform the configured transfer, then fire the handler."""
        fields = self.unpack_ctrl(self._ctrl)
        size = 1 << fields["size"]
        count = self._count
        self._busy = True
        if self._read_obj is not None and self._write_obj is not None:
            source = memoryview(self._read_obj).cast("B")
            dest = memoryview(self._write_obj).cast("B")
            total = min(count * size, len(source), len(dest))
            if fields["bswap"] and size > 1:
                chunk = bytearray(source[:total])
                for i in range(0, total - size + 1, size):
                    chunk[i:i + size] = chunk[i:i + size][::-1]
                dest[:total] = chunk
            else:
                dest[:total] = source[:total]
            if fields["inc_read"]:
                self._read += total
            if fields["inc_write"]:
                self._write += total
        state.emit_event("dma_transfer", {"channel": self.channel, "count": count})
        self._busy = False
        self._count = 0
        handler = self._handler
        if handler is not None:
            handler(self)
        chain = fields["chain_to"]
        if chain != self.channel and fields["enable"]:
            state.emit_event("dma_chain", {"channel": self.channel, "to": chain})


class DMATimer:
    """DMA pacing timer (v1.29): ``freq = system_clock * X / Y``.

    Four timers exist on rp2; ``int(timer)`` is the DMA ``treq_sel`` index.
    """

    _NUM_TIMERS = 4
    _in_use: set = set()

    def __init__(self, timer_id=None, *, freq=None, ratio=None) -> None:
        """Claim a DMA timer and set its rate.

        Args:
            timer_id: Timer index, or None to take the first free one.
            freq: Wanted frequency in Hz (the nearest reachable rate is used).
            ratio: ``(X, Y)`` 16-bit fraction of the system clock. Wins over
                ``freq`` when both are given.

        Raises:
            ValueError: If neither ``freq`` nor ``ratio`` is given, or the
                values are out of range.
            OSError: If every timer is already in use (or ``timer_id`` is).
        """
        from math import gcd
        import machine

        if ratio is None and freq is None:
            raise ValueError("freq or ratio is required")
        if timer_id is None:
            free = [i for i in range(self._NUM_TIMERS) if i not in self._in_use]
            if not free:
                raise OSError(16, "EBUSY")
            timer_id = free[0]
        elif not 0 <= timer_id < self._NUM_TIMERS:
            raise ValueError("invalid timer_id")
        elif timer_id in self._in_use:
            raise OSError(16, "EBUSY")

        sys_hz = machine.freq()
        if ratio is not None:
            x, y = ratio
        else:
            if freq <= 0:
                raise ValueError("freq must be positive")
            divisor = gcd(freq, sys_hz)
            x, y = freq // divisor, sys_hz // divisor
            if max(x, y) > 0xFFFF:  # not exactly representable: scale down
                scale = max(x, y) / 0xFFFF
                x, y = max(1, round(x / scale)), max(1, round(y / scale))
        if not (0 < x <= 0xFFFF and 0 < y <= 0xFFFF):
            raise ValueError("ratio values must be 1..65535")
        self._id = timer_id
        self.ratio = (x, y)
        self.freq = sys_hz * x // y
        self._in_use.add(timer_id)
        state.emit_event("dma_timer_init", {"id": timer_id, "freq": self.freq})

    def __int__(self) -> int:
        """Return the DMA ``treq_sel`` value for this timer."""
        return 0x3B + self._id

    def close(self) -> None:
        """Release the timer so another can claim it."""
        self._in_use.discard(self._id)


# Helper to get unique ID
def bootsel_button() -> int:
    """Check if BOOTSEL button is pressed (always False in mock)."""
    return 0
