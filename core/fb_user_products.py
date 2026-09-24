"""fb_user_products.py — user-defined Charts products: a formula over named
model fields, drawn like every other chart.

WHAT A USER PRODUCT IS. A name, a formula such as `t850 - t500` or
`max(0, cape) * srh01 / 1e5`, a colormap, contour levels, units and a
title. forecast_maps draws it for whatever model (or fan of models and
hours) the Charts page is on, provided that model carries the fields the
formula names. The definitions are stored beside the presets in
recipes.json (fb_recipes) and appear in the Charts picker under
"My Products".

SAFETY. The formula is text a person typed, and it is replayed by a
headless batch runner as well as by the GUI. It is therefore NEVER handed
to eval() or compile(). It is parsed with ast.parse(mode='eval') and the
tree is checked against a short whitelist:

  * numbers (int / float; no strings, bytes, bools or complex)
  * the field names in FIELDS (and the aliases in ALIASES)
  * + - * / ** and unary + -
  * comparisons < <= > >= == != (chains allowed) and `and` / `or`
  * calls to the functions in FUNCTIONS, by bare name, positional args only

Everything else -- attributes, subscripts, lambdas, comprehensions,
keyword arguments, starred arguments, names that are not fields -- is
refused with a message saying what was found. The accepted tree is then
walked by `evaluate`, which maps each node onto the matching numpy
operation. There is no path from the formula to Python's own evaluator.

FIELDS. Each name maps to something forecast_maps already fetches:

  upper air   t850 td850 rh850 z850 u850 v850 wspd850  (every level in
              UA_LEVELS; the engine's blend_upper_air_models path)
  surface     t2m td2m u10 v10 wspd10 mslp  (its surface/MSLP path)
  parcel      sbcape sbcin mlcape mlcin mucape mucin cape3 dcape sbli
  kinematic   srh01 srh03
              (the isobaric profile stack the CAPE / helicity charts use)

Only the fields a formula names are fetched: `requirements()` says which
levels, whether the surface, and which profile families.

UNITS. Every field carries a unit, and `infer_units` works the formula's
unit out: adding or comparing unlike quantities (a temperature plus a
height) is an ERROR; a declared unit that disagrees with the worked-out
one is a WARNING, because an index like `cape * srh01 / 1e5` is
legitimately "dimensionless" to the person who wrote it.

No engine import in here, so the tests (and the GUI dialog) read it with
no display and no network. numpy is the only dependency.
"""
# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
# --- end FrostByte paths ---
import ast
import difflib
import hashlib
import json
import re
from fractions import Fraction

import numpy as np

MAX_FORMULA_CHARS = 400
MAX_NODES = 200
MAX_POWER = 8           # |exponent| ceiling on **: a guard, not a limit anyone needs
MAX_LEVELS = 200
NAME_MAX_CHARS = 60

# ---------------------------------------------------------------------------
# The field catalog
# ---------------------------------------------------------------------------
# Pressure levels (hPa) the forecast engine's upper-air path fetches for
# every model with isobaric data. A model whose feed lacks one (HRRR tops at
# 500 hPa over NCSS) is refused by forecast_maps._level_ok with its own
# message, exactly as a built-in 300 mb chart would be.
UA_LEVELS = (1000, 925, 850, 700, 500, 300, 250, 200)

# (unit, description) for each upper-air quantity, and the display-grid
# array it is read from (see forecast_maps._user_fetch)
_UA_KINDS = {
    't': ('°C', 'temperature'),
    'td': ('°C', 'dewpoint'),
    'rh': ('%', 'relative humidity'),
    'z': ('dam', 'geopotential height'),
    'u': ('kt', 'west-to-east wind'),
    'v': ('kt', 'south-to-north wind'),
    'wspd': ('kt', 'wind speed'),
}


def _build_fields():
    out = {}
    for lev in UA_LEVELS:
        for k, (unit, what) in _UA_KINDS.items():
            out[f'{k}{lev}'] = dict(source='ua', level=lev * 100, key=k,
                                    units=unit, desc=f'{lev} hPa {what}')
    for name, key, unit, what in (
            ('t2m', 't2m', '°C', '2 m temperature'),
            ('td2m', 'td2m', '°C', '2 m dewpoint'),
            ('u10', 'u10', 'kt', '10 m west-to-east wind'),
            ('v10', 'v10', 'kt', '10 m south-to-north wind'),
            ('wspd10', 'wspd10', 'kt', '10 m wind speed'),
            ('mslp', 'mslp', 'hPa', 'mean sea-level pressure')):
        out[name] = dict(source='sfc', level=None, key=key, units=unit,
                         desc=what)
    # profile-stack fields: key is the name compute_parcel_fields /
    # compute_kinematics gives the array, family which of the two makes it
    for name, key, fam, unit, what in (
            ('sbcape', 'sbcape', 'parcel', 'J/kg', 'surface-based CAPE'),
            ('sbcin', 'sbcin', 'parcel', 'J/kg', 'surface-based CIN'),
            ('mlcape', 'mlcape', 'parcel', 'J/kg', '100 hPa mixed-layer CAPE'),
            ('mlcin', 'mlcin', 'parcel', 'J/kg', '100 hPa mixed-layer CIN'),
            ('mucape', 'mucape_calc', 'parcel', 'J/kg', 'most-unstable CAPE'),
            ('mucin', 'mucin', 'parcel', 'J/kg', 'most-unstable CIN'),
            ('cape3', 'cape3', 'parcel', 'J/kg', '0-3 km mixed-layer CAPE'),
            ('dcape', 'dcape', 'parcel', 'J/kg', 'downdraft CAPE'),
            ('sbli', 'sbli', 'parcel', '°C', 'surface-based lifted index'),
            ('srh01', 'srh1', 'kine', 'm²/s²', '0-1 km storm-relative helicity'),
            ('srh03', 'srh3', 'kine', 'm²/s²', '0-3 km storm-relative helicity')):
        out[name] = dict(source='prof', level=None, key=key, family=fam,
                         units=unit, desc=what)
    return out


FIELDS = _build_fields()

# Shorter spellings people reach for. Resolved before anything else, so an
# alias and its target are the same field everywhere (fetch, units, tests).
ALIASES = {'cape': 'sbcape', 'cin': 'sbcin', 'srh1': 'srh01', 'srh3': 'srh03',
           'pmsl': 'mslp'}


def _where(cond, a, b):
    return np.where(cond, a, b)


def _clip(x, lo, hi):
    return np.clip(x, lo, hi)


def _min(*a):
    out = a[0]
    for x in a[1:]:
        out = np.fmin(out, x)
    return out


def _max(*a):
    out = a[0]
    for x in a[1:]:
        out = np.fmax(out, x)
    return out


# name: (callable, min args, max args)
FUNCTIONS = {
    'abs': (np.abs, 1, 1),
    'sqrt': (np.sqrt, 1, 1),
    'min': (_min, 2, 8),
    'max': (_max, 2, 8),
    'where': (_where, 3, 3),
    'clip': (_clip, 3, 3),
    'hypot': (np.hypot, 2, 2),
}

_BINOPS = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply,
           ast.Div: np.true_divide, ast.Pow: np.power}
_CMPOPS = {ast.Lt: np.less, ast.LtE: np.less_equal, ast.Gt: np.greater,
           ast.GtE: np.greater_equal, ast.Eq: np.equal, ast.NotEq: np.not_equal}
_OP_TEXT = {ast.Add: '+', ast.Sub: '-', ast.Mult: '*', ast.Div: '/',
            ast.Pow: '**', ast.Mod: '%', ast.FloorDiv: '//',
            ast.MatMult: '@', ast.BitAnd: '&', ast.BitOr: '|',
            ast.BitXor: '^', ast.LShift: '<<', ast.RShift: '>>'}


class FormulaError(ValueError):
    """A formula that cannot be drawn, with a message meant for a person."""


def canonical(name):
    return ALIASES.get(name, name)


# ---------------------------------------------------------------------------
# Parse + whitelist
# ---------------------------------------------------------------------------
def _describe(node):
    """A few words naming a refused node, for the error message."""
    names = {ast.Attribute: 'attribute access (a.b)',
             ast.Subscript: 'indexing (a[b])', ast.Lambda: 'lambda',
             ast.ListComp: 'a list comprehension',
             ast.GeneratorExp: 'a generator expression',
             ast.SetComp: 'a set comprehension',
             ast.DictComp: 'a dict comprehension', ast.List: 'a list',
             ast.Tuple: 'a tuple', ast.Dict: 'a dict', ast.Set: 'a set',
             ast.IfExp: "'x if c else y' (use where(c, x, y))",
             ast.Starred: 'a starred argument',
             ast.JoinedStr: 'a string', ast.NamedExpr: "':='",
             ast.Await: 'await'}
    for cls, text in names.items():
        if isinstance(node, cls):
            return text
    return type(node).__name__


def _suggest(name):
    pool = sorted(set(FIELDS) | set(ALIASES) | set(FUNCTIONS))
    close = difflib.get_close_matches(name, pool, n=3, cutoff=0.6)
    return f" Did you mean {', '.join(close)}?" if close else ""


def _check(node, fields, allow_call_name=False):
    """Walk the tree, refusing anything outside the whitelist and collecting
    the (canonical) field names into `fields`."""
    if isinstance(node, ast.Expression):
        return _check(node.body, fields)
    if isinstance(node, ast.Constant):
        v = node.value
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise FormulaError(f"Only numbers are allowed as constants, not "
                               f"{type(v).__name__} {v!r}.")
        if not np.isfinite(float(v)):
            raise FormulaError(f"The number {v!r} is not finite.")
        return
    if isinstance(node, ast.Name):
        if not isinstance(node.ctx, ast.Load):
            raise FormulaError("A formula cannot assign to a name.")
        n = node.id
        if n in FUNCTIONS and not allow_call_name:
            raise FormulaError(f"'{n}' is a function; call it as {n}(...).")
        if n in FUNCTIONS:
            return
        c = canonical(n)
        if c not in FIELDS:
            raise FormulaError(f"Unknown field '{n}'.{_suggest(n)}")
        fields.add(c)
        return
    if isinstance(node, ast.BinOp):
        if type(node.op) not in _BINOPS:
            raise FormulaError(f"The operator '{_OP_TEXT.get(type(node.op), '?')}'"
                               f" is not allowed (use + - * / **).")
        if isinstance(node.op, ast.Pow):
            e = node.right
            if isinstance(e, ast.UnaryOp) and isinstance(e.op, (ast.USub, ast.UAdd)):
                e = e.operand
            if not (isinstance(e, ast.Constant) and isinstance(e.value, (int, float))
                    and not isinstance(e.value, bool)):
                raise FormulaError("The exponent after ** must be a plain number.")
            if abs(float(e.value)) > MAX_POWER:
                raise FormulaError(f"Exponents above {MAX_POWER} are not allowed.")
        _check(node.left, fields)
        _check(node.right, fields)
        return
    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, (ast.USub, ast.UAdd)):
            raise FormulaError("Only unary + and - are allowed "
                               "(no 'not' or '~'; use a comparison).")
        _check(node.operand, fields)
        return
    if isinstance(node, ast.Compare):
        for op in node.ops:
            if type(op) not in _CMPOPS:
                raise FormulaError("Only < <= > >= == != comparisons are allowed.")
        _check(node.left, fields)
        for c in node.comparators:
            _check(c, fields)
        return
    if isinstance(node, ast.BoolOp):
        for v in node.values:
            _check(v, fields)
        return
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise FormulaError(f"Only the functions {', '.join(sorted(FUNCTIONS))} "
                               f"can be called, by name.")
        fn = node.func.id
        if fn not in FUNCTIONS:
            raise FormulaError(f"'{fn}' is not an allowed function (allowed: "
                               f"{', '.join(sorted(FUNCTIONS))}).{_suggest(fn)}")
        if node.keywords:
            raise FormulaError(f"{fn}() takes positional arguments only.")
        _f, lo, hi = FUNCTIONS[fn]
        n = len(node.args)
        if not lo <= n <= hi:
            want = str(lo) if lo == hi else f"{lo} to {hi}"
            raise FormulaError(f"{fn}() takes {want} argument"
                               f"{'' if want == '1' else 's'}, not {n}.")
        for a in node.args:
            _check(a, fields)
        return
    raise FormulaError(f"{_describe(node)} is not allowed in a formula.")


def parse(formula):
    """-> (tree, frozenset of canonical field names). Raises FormulaError.

    ast.parse only builds a tree; nothing in it is run. The whitelist walk
    happens before anything else looks at the tree."""
    if not isinstance(formula, str):
        raise FormulaError("The formula must be text.")
    text = formula.strip()
    if not text:
        raise FormulaError("The formula is empty.")
    if len(text) > MAX_FORMULA_CHARS:
        raise FormulaError(f"The formula is longer than {MAX_FORMULA_CHARS} "
                           f"characters.")
    if '\n' in text or '\r' in text or ';' in text:
        raise FormulaError("A formula is one expression on one line.")
    try:
        tree = ast.parse(text, mode='eval')
    except SyntaxError as e:
        col = f" near column {e.offset}" if e.offset else ""
        raise FormulaError(f"The formula doesn't read as an expression{col}: "
                           f"{e.msg}.") from None
    except (ValueError, RecursionError, MemoryError):
        raise FormulaError("The formula could not be read.") from None
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise FormulaError("The formula is too long to draw.")
    fields = set()
    _check(tree, fields)
    if not fields:
        raise FormulaError("The formula names no model field, so there is "
                           "nothing to map.")
    return tree, frozenset(fields)


def referenced_fields(formula):
    return parse(formula)[1]


# ---------------------------------------------------------------------------
# Evaluation — a tree walk onto numpy, never eval()
# ---------------------------------------------------------------------------
def _eval(node, env):
    if isinstance(node, ast.Expression):
        return _eval(node.body, env)
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        return env[canonical(node.id)]
    if isinstance(node, ast.BinOp):
        return _BINOPS[type(node.op)](_eval(node.left, env),
                                      _eval(node.right, env))
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, env)
        return np.negative(v) if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.Compare):
        left = _eval(node.left, env)
        out = None
        for op, comp in zip(node.ops, node.comparators):
            right = _eval(comp, env)
            r = _CMPOPS[type(op)](left, right)
            out = r if out is None else np.logical_and(out, r)
            left = right
        return out
    if isinstance(node, ast.BoolOp):
        fn = np.logical_and if isinstance(node.op, ast.And) else np.logical_or
        vals = [_eval(v, env) for v in node.values]
        out = vals[0]
        for v in vals[1:]:
            out = fn(out, v)
        return out
    if isinstance(node, ast.Call):
        fn = FUNCTIONS[node.func.id][0]
        return fn(*[_eval(a, env) for a in node.args])
    # parse() refuses anything else; reaching here means the tree was not
    # one parse() produced
    raise FormulaError(f"{_describe(node)} is not allowed in a formula.")


def evaluate(formula, fields):
    """Evaluate `formula` over `fields` ({name: array}, all one shape).

    Returns a float64 array with every non-finite cell (division by zero,
    sqrt of a negative) as NaN, so the chart leaves it blank rather than
    drawing an infinity. Raises FormulaError for a bad formula or a field
    that was not supplied."""
    tree, need = parse(formula)
    env = {}
    shape = None
    for name in need:
        if name not in fields or fields[name] is None:
            raise FormulaError(f"No data for '{name}' ({FIELDS[name]['desc']}).")
        a = np.asarray(fields[name], dtype='float64')
        if shape is None:
            shape = a.shape
        elif a.shape != shape:
            raise FormulaError(f"'{name}' is on a {a.shape} grid, not {shape}.")
        env[name] = a
    with np.errstate(all='ignore'):
        out = np.asarray(_eval(tree, env), dtype='float64')
    if out.shape != shape:
        out = np.broadcast_to(out, shape).copy()
    out[~np.isfinite(out)] = np.nan
    return out


# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------
# A unit is a tuple of (atom, Fraction exponent) pairs, sorted. None is a
# bare number, which takes on whatever it is combined with (t850 + 273.15);
# BOOL is a comparison's result, usable as 0/1 in arithmetic.
BOOL = ('bool',)
_SUP = str.maketrans('0123456789-/', '⁰¹²³⁴⁵⁶⁷⁸⁹⁻ᐟ')


def _u(atom):
    return ((atom, Fraction(1)),)


def _combine(a, b, sign):
    d = {}
    for atom, e in (a or ()):
        d[atom] = d.get(atom, 0) + e
    for atom, e in (b or ()):
        d[atom] = d.get(atom, 0) + sign * e
    return tuple(sorted((k, v) for k, v in d.items() if v != 0))


def _scale(a, k):
    return tuple(sorted((atom, e * k) for atom, e in (a or ()) if e * k != 0))


def _num(u):
    """A comparison result is a number (0/1) once arithmetic touches it."""
    return () if u == BOOL else u


def format_units(u):
    """'°C', '(J/kg)·(m²/s²)', 'kt²', '1/kt', '' for a pure number."""
    if u is None or u == ():
        return ''
    if u == BOOL:
        return 'true/false'
    many = len(u) > 1

    def one(atom, e):
        a = f'({atom})' if (many or e != 1) and '/' in atom else atom
        if e == 1:
            return a
        s = str(e.numerator) if e.denominator == 1 else f'{e.numerator}/{e.denominator}'
        return a + s.translate(_SUP)
    num = [one(a, e) for a, e in u if e > 0]
    den = [one(a, -e) for a, e in u if e < 0]
    top = '·'.join(num) if num else '1'
    if not den:
        return top
    bot = '·'.join(den)
    return f"{top}/{bot if len(den) == 1 else '(' + bot + ')'}"


def _same(a, b, what):
    """The unit of a + b (or a compared with b)."""
    a, b = _num(a), _num(b)
    if a is None:
        return b
    if b is None:
        return a
    if a != b:
        raise FormulaError(f"Can't {what} {format_units(a) or 'a pure number'} "
                           f"and {format_units(b) or 'a pure number'}.")
    return a


def _units(node):
    if isinstance(node, ast.Expression):
        return _units(node.body)
    if isinstance(node, ast.Constant):
        return None
    if isinstance(node, ast.Name):
        return _u(FIELDS[canonical(node.id)]['units'])
    if isinstance(node, ast.UnaryOp):
        return _num(_units(node.operand))
    if isinstance(node, ast.BinOp):
        a, b = _units(node.left), _units(node.right)
        if isinstance(node.op, ast.Add):
            return _same(a, b, 'add')
        if isinstance(node.op, ast.Sub):
            return _same(a, b, 'subtract')
        if isinstance(node.op, ast.Mult):
            a, b = _num(a), _num(b)
            return None if a is None and b is None else _combine(a, b, 1)
        if isinstance(node.op, ast.Div):
            a, b = _num(a), _num(b)
            return None if a is None and b is None else _combine(a, b, -1)
        # Pow: the exponent is a constant (parse() insists)
        e = node.right
        neg = isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.USub)
        val = (e.operand if isinstance(e, ast.UnaryOp) else e).value
        k = Fraction(val).limit_denominator(12) * (-1 if neg else 1)
        a = _num(a)
        return None if a is None else _scale(a, k)
    if isinstance(node, ast.Compare):
        u = _units(node.left)
        for c in node.comparators:
            u = _same(u, _units(c), 'compare')
        return BOOL
    if isinstance(node, ast.BoolOp):
        for v in node.values:
            if _units(v) != BOOL:
                raise FormulaError("'and' / 'or' join comparisons, e.g. "
                                   "(cape > 1000) and (srh01 > 100).")
        return BOOL
    if isinstance(node, ast.Call):
        fn = node.func.id
        us = [_units(a) for a in node.args]
        if fn == 'sqrt':
            u = _num(us[0])
            return None if u is None else _scale(u, Fraction(1, 2))
        if fn == 'abs':
            return _num(us[0])
        if fn == 'where':
            if us[0] != BOOL:
                raise FormulaError("where()'s first argument is a condition, "
                                   "e.g. where(t850 < 0, 1, 0).")
            return _same(us[1], us[2], 'choose between')
        # min, max, clip, hypot: every argument the same kind of quantity
        u = us[0]
        for v in us[1:]:
            u = _same(u, v, f'take {fn}() of')
        return u
    raise FormulaError(f"{_describe(node)} is not allowed in a formula.")


def infer_units(formula):
    """The formula's unit as text ('' for a pure number). Raises
    FormulaError on adding / comparing unlike quantities."""
    tree, _ = parse(formula)
    u = _units(tree)
    if u == BOOL:
        return '0/1'
    return format_units(u)


_UNIT_SPELLINGS = {'c': '°c', 'degc': '°c', 'deg c': '°c', 'celsius': '°c',
                   'k': '°c',       # a temperature DIFFERENCE is the same in K
                   'kts': 'kt', 'knots': 'kt', 'knot': 'kt',
                   'mb': 'hpa', 'j kg-1': 'j/kg', 'j kg^-1': 'j/kg',
                   'm2/s2': 'm²/s²', 'm^2/s^2': 'm²/s²', 'm2 s-2': 'm²/s²',
                   'percent': '%', 'none': '', 'dimensionless': '',
                   'index': '', 'unitless': '', '-': ''}


def _norm_unit(text):
    t = re.sub(r'\s+', ' ', str(text or '').strip().lower())
    return _UNIT_SPELLINGS.get(t, t)


# ---------------------------------------------------------------------------
# Levels, colormaps, the whole definition
# ---------------------------------------------------------------------------
def parse_levels(spec):
    """'0:100:10' (start:stop:step, stop included) or '0, 5, 10, 20' or a
    list of numbers -> sorted list of floats. Raises FormulaError."""
    if isinstance(spec, (list, tuple)):
        vals = spec
    else:
        text = str(spec or '').strip()
        if not text:
            raise FormulaError("Give contour levels, e.g. 0:100:10 or 0, 5, 10.")
        if ':' in text:
            parts = [p.strip() for p in text.split(':')]
            if len(parts) != 3:
                raise FormulaError("A level range is start:stop:step, e.g. -20:20:2.")
            try:
                a, b, s = (float(p) for p in parts)
            except ValueError:
                raise FormulaError(f"'{text}' is not start:stop:step numbers.") from None
            if s <= 0 or b <= a:
                raise FormulaError("A level range needs stop above start and a "
                                   "positive step.")
            n = int(np.floor((b - a) / s + 1e-9)) + 1
            if n > MAX_LEVELS:
                raise FormulaError(f"That is {n} levels; the most is {MAX_LEVELS}.")
            vals = [a + i * s for i in range(n)]
        else:
            vals = [p for p in re.split(r'[,\s]+', text) if p]
    try:
        out = sorted({round(float(v), 10) for v in vals})
    except (TypeError, ValueError):
        raise FormulaError("Contour levels must be numbers.") from None
    if not all(np.isfinite(out)):
        raise FormulaError("Contour levels must be finite numbers.")
    if len(out) < 2:
        raise FormulaError("Give at least two contour levels.")
    if len(out) > MAX_LEVELS:
        raise FormulaError(f"At most {MAX_LEVELS} contour levels.")
    return out


def levels_text(levels):
    """The editor's spelling of stored levels: 'start:stop:step' when they
    are evenly spaced, else the list."""
    lv = [float(x) for x in levels or []]
    if len(lv) >= 3:
        d = np.diff(lv)
        if np.allclose(d, d[0], rtol=1e-6, atol=1e-9):
            return f"{lv[0]:g}:{lv[-1]:g}:{d[0]:g}"
    return ", ".join(f"{x:g}" for x in lv)


def colormap_ok(name):
    """Is `name` a colormap matplotlib knows? Imported lazily so the parser
    tests need no matplotlib; with none installed, any name passes here and
    the engine falls back when it draws."""
    try:
        import matplotlib
    except ImportError:
        return True
    try:
        matplotlib.colormaps[str(name)]
        return True
    except (KeyError, ValueError, AttributeError):
        return False


DEFAULT_CMAP = 'viridis'


def validate(defn):
    """Check a definition. -> (clean record, [errors], [warnings]).

    The record is what gets stored; errors mean it cannot be saved or drawn;
    warnings are for the person (a unit that disagrees with the formula) and
    never block."""
    errors, warnings = [], []
    d = defn if isinstance(defn, dict) else {}
    name = str(d.get('name') or '').strip()
    if not name:
        errors.append("Give the product a name.")
    elif len(name) > NAME_MAX_CHARS:
        errors.append(f"Keep the name to {NAME_MAX_CHARS} characters.")
    formula = str(d.get('formula') or '').strip()
    fields, inferred = (), None
    try:
        fields = sorted(referenced_fields(formula))
        inferred = infer_units(formula)
    except FormulaError as e:
        errors.append(f"Formula: {e}")
    cmap = str(d.get('cmap') or DEFAULT_CMAP).strip()
    if not colormap_ok(cmap):
        close = ''
        try:
            import matplotlib
            m = difflib.get_close_matches(cmap, list(matplotlib.colormaps), n=3)
            close = f" Did you mean {', '.join(m)}?" if m else ''
        except Exception:
            pass
        errors.append(f"'{cmap}' is not a colormap.{close}")
    levels = []
    try:
        levels = parse_levels(d.get('levels'))
    except FormulaError as e:
        errors.append(f"Levels: {e}")
    units = str(d.get('units') or '').strip()
    if inferred is not None:
        if not units:
            units = inferred
        elif _norm_unit(units) != _norm_unit(inferred):
            warnings.append(f"The formula works out to "
                            f"{inferred or 'a pure number'}, but the units say "
                            f"'{units}'. The chart will be labelled '{units}'.")
    title = str(d.get('title') or '').strip() or name
    if len(title) > 80:
        errors.append("Keep the title to 80 characters.")
    rec = {'name': name, 'formula': formula, 'cmap': cmap, 'levels': levels,
           'units': units, 'title': title, 'fields': list(fields)}
    return rec, errors, warnings


def revision(rec):
    """A short fingerprint of everything that changes the picture.

    It rides in the command line (--user-rev), so the Charts page's frame
    keys (fb_ana_rota.key) change when the definition does. Without it a
    fan rendered before an edit would answer for the edited product for
    ever: the argv would be the same, only the recipe behind the name
    moved."""
    body = {k: rec.get(k) for k in ('formula', 'cmap', 'levels', 'units', 'title')}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=True)
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:10]


def slug(name):
    s = re.sub(r'[^a-z0-9]+', '', str(name).lower())
    return s[:24] or 'product'


# ---------------------------------------------------------------------------
# What a formula needs from a model
# ---------------------------------------------------------------------------
def requirements(fields):
    """-> {'ua_levels': sorted Pa levels, 'surface': bool,
           'profile': sorted families ('kine', 'parcel')}"""
    ua, sfc, fam = set(), False, set()
    for n in fields:
        spec = FIELDS[canonical(n)]
        if spec['source'] == 'ua':
            ua.add(spec['level'])
        elif spec['source'] == 'sfc':
            sfc = True
        else:
            fam.add(spec['family'])
    return {'ua_levels': sorted(ua, reverse=True), 'surface': sfc,
            'profile': sorted(fam)}


def field_help():
    """[(name, units, description)] for the editor dialog's reference list."""
    return [(n, s['units'], s['desc']) for n, s in FIELDS.items()]


# ---------------------------------------------------------------------------
# Store (fb_recipes owns the file; this is the product-shaped face of it)
# ---------------------------------------------------------------------------
def list_products():
    import fb_recipes
    return fb_recipes.list_products()


def get_product(name):
    import fb_recipes
    return fb_recipes.get_product(name)


def save_product(defn, old_name=None):
    """Validate and store. -> (record, warnings). Raises FormulaError with
    every error joined when the definition cannot be saved."""
    import fb_recipes
    rec, errors, warnings = validate(defn)
    if errors:
        raise FormulaError("\n".join(errors))
    fb_recipes.upsert_product(rec, old_name=old_name)
    return rec, warnings


def delete_product(name):
    import fb_recipes
    return fb_recipes.delete_product(name)


def command_args(rec):
    """The forecast_maps argv tail for one product: subcommand and its
    options, without --model/--fhr (the Charts page appends those)."""
    return ['user', '--user-product', rec['name'],
            '--user-rev', revision(rec)]
