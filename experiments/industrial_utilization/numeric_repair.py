"""Exact normalization routines used by the WATERS MILP bridge."""
from __future__ import annotations
import math, re
from fractions import Fraction

TOKEN = re.compile(r'[+-]|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|[A-Za-z_][A-Za-z_0-9]*')
TIME_VAR = re.compile(r'(?:z|m_\d+|abs_m_\d+)\Z')


def expression(text):
    tokens = TOKEN.findall(text)
    if ''.join(tokens) != re.sub(r'\s+', '', text):
        raise ValueError(f'Unsupported LP expression: {text}')
    terms = {}; i = 0; sign = 1
    while i < len(tokens):
        if i and tokens[i] not in ('+', '-'):
            raise ValueError(f'Missing LP operator: {text}')
        if tokens[i] in ('+', '-'):
            sign = 1 if tokens[i] == '+' else -1; i += 1
        if i >= len(tokens): raise ValueError(text)
        if tokens[i][0].isdigit() or tokens[i][0] == '.':
            coef = Fraction(tokens[i]); i += 1
            if i == len(tokens):
                if coef == 0: break
                raise ValueError(f'Nonzero LP constant on left: {text}')
        else:
            coef = Fraction(1)
        name = tokens[i]; i += 1
        if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*',name):
            raise ValueError(f'Invalid LP variable: {text}')
        terms[name] = terms.get(name, Fraction(0)) + sign * coef
        sign = 1
    return terms


def number(x):
    x = Fraction(x)
    return str(x.numerator) if x.denominator == 1 else format(float(x), '.17g')


def format_terms(terms):
    parts = []
    for name, coefficient in terms.items():
        if not coefficient: continue
        term = name if abs(coefficient) == 1 else f'{number(abs(coefficient))} {name}'
        parts.append((' - ' if coefficient < 0 else ' + ') + term)
    return ''.join(parts).lstrip(' +') if parts else '0'


def normalize_lp(lp_text, scale, mode='lex'):
    """Exact positive variable/row substitutions, serialized at double precision.

    Integer producer indices/quotients/residue selectors are untouched. z, m and
    abs_m become time/scale. TD has a scale-tick lattice for the guarded default
    configuration checked by the caller. Native lex keeps the secondary objective.
    weighted mode tightens the old dominating coefficient using this lattice.
    """
    scale = int(scale)
    if scale < 1: raise ValueError('scale must be positive')
    result = []; metadata = {'time_scale': scale, 'objective_mode': mode, 'tick_reconstruction': {}}
    scaled_names = set()
    for raw in lp_text.splitlines():
        line = raw.strip().rstrip(';')
        if not line: continue
        if line.startswith('int '):
            names = line[4:].replace(',', ' ').split()
            if any(TIME_VAR.fullmatch(n) for n in names):
                raise ValueError('Cannot rescale integral time variables')
            result.append(line + ';'); continue
        if line.startswith('min:'):
            terms = expression(line[4:].strip())
            old_weight = terms.get('z')
            if old_weight is None or old_weight <= 0: raise ValueError('Missing TD objective')
            if any(not TIME_VAR.fullmatch(n) for n in terms):
                raise ValueError('Unexpected non-time secondary objective')
            metadata['original_primary_weight'] = number(old_weight)
            # Divide the complete objective by scale after substitution. All
            # secondary coefficients remain +/-1 in normalized time units.
            if mode == 'lex': terms['z'] = Fraction(1)
            elif mode == 'weighted': terms['z'] = Fraction(math.floor((old_weight - 1) / scale) + 1)
            elif mode != 'original': raise ValueError(mode)
            metadata['normalized_primary_weight'] = number(terms['z'])
            result.append('min: ' + format_terms(terms) + ';'); continue
        prefix = ''
        if ':' in line:
            prefix, line = line.split(':', 1); prefix += ': '
        lhs, op, rhs = re.split(r'\s*(<=|>=|=)\s*', line)
        terms = expression(lhs); rhs = Fraction(rhs)
        m_names = [n for n in terms if re.fullmatch(r'm_\d+', n)]
        if op == '=' and len(m_names) == 1 and terms[m_names[0]] == 1:
            if rhs or any(c.denominator != 1 for c in terms.values()) or any(not re.fullmatch(r'(?:m_\d+|a_\d+|y_\d+_\d+)',n) for n in terms):
                raise ValueError('Unexpected read-offset equality')
            metadata['tick_reconstruction'][m_names[0]] = {n: int(-c) for n,c in terms.items() if n != m_names[0]}
        is_time_row = any(TIME_VAR.fullmatch(n) for n in terms)
        if is_time_row:
            row_scale = scale
        else:
            integers = [abs(c.numerator) for c in terms.values() if c]
            row_scale = math.gcd(*integers) if integers and all(c.denominator == 1 for c in terms.values()) else 1
            row_scale = max(1, row_scale)
        for name in terms:
            if TIME_VAR.fullmatch(name):
                terms[name] *= scale; scaled_names.add(name)
            terms[name] /= row_scale
        result.append(prefix + format_terms(terms) + ' ' + op + ' ' + number(rhs / row_scale) + ';')
    metadata['scaled_variables'] = sorted(scaled_names)
    return '\n'.join(result) + '\n', metadata


def assert_td_lattice(fg, scale):
    # Sufficient condition valid even for local-source layers. No fractional
    # source phase is silently rounded by the numerical reformulation.
    tasks = list(fg.tasks.values())
    anchor = tasks[0].phi
    if any(t.T % scale or (t.phi - anchor) % scale for t in tasks):
        raise ValueError('TD lattice is not a multiple of the requested time unit')


