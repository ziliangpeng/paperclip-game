#!/usr/bin/env python3
"""Exact rational checks for the polynomial and finite-range bounds in README.md."""
from fractions import Fraction as F
from math import comb, factorial, isqrt

# Exact binary64 values from libm 0.2.16 src/math/{log10,pow}.rs (Cargo.lock).
LOG = (
    '0x1.5555555555593p-1',
    '0x1.999999997fa04p-2',
    '0x1.2492494229359p-2',
    '0x1.c71c51d8e78afp-3',
    '0x1.7466496cb03dep-3',
    '0x1.39a09d078c69fp-3',
    '0x1.2f112df3e5244p-3',
)
POW_LOG = (
    '0x1.3333333333303p-1',
    '0x1.b6db6db6fabffp-2',
    '0x1.55555518f264dp-2',
    '0x1.17460a91d4101p-2',
    '0x1.d864a93c9db65p-3',
    '0x1.a7e284a454eefp-3',
)
POW_EXP = (
    '0x1.555555555553ep-3',
    '-0x1.6c16c16bebd93p-9',
    '0x1.1566aaf25de2cp-14',
    '-0x1.bbd41c5d26bf1p-20',
    '0x1.6376972bea4d0p-25',
)
LOG_SPLIT = (
    '0x1.bcb7b15200000p-2',
    '0x1.b9438ca9aadd5p-36',
    '0x1.34413509f6000p-2',
    '0x1.9fef311f12b36p-42',
)
POW_SPLIT = (
    '0x1.ec709e0000000p-1',
    '-0x1.e2fe0145b01f5p-28',
    '0x1.62e4300000000p-1',
    '-0x1.05c610ca86c39p-29',
    '0x1.2b80340000000p-1',
    '0x1.cfdeb43cfd006p-27',
)


def exact_floats(words):
    return tuple(F(float.fromhex(word)) for word in words)


def bernstein_bound(coefficients, upper, pieces=16):
    """Convex hull of exact Bernstein coefficients on each closed subinterval."""
    degree = len(coefficients) - 1
    width = upper / pieces
    best = F(0)
    for i in range(pieces):
        left = i * width
        powers = [
            width**j * sum(coefficients[k] * comb(k, j) * left**(k-j)
                           for k in range(j, degree+1))
            for j in range(degree+1)
        ]
        best = max(best, *(
            abs(sum(powers[j] * F(comb(k, j), comb(degree, j)) for j in range(k+1)))
            for k in range(degree+1)
        ))
    return best


def log_residual(poly, first, multiplier, max_s):
    # Atanh series in s^2; the tail after term 16 is majorized geometrically.
    coeffs = [F(0)] * first + [
        (poly[i-first] if i-first < len(poly) else F(0)) - F(multiplier, 2*i+1)
        for i in range(first, 17)
    ]
    upper = max_s**2
    return bernstein_bound(coeffs, upper) + multiplier * upper**17 / (35*(1-upper))


def exp_residual(poly, max_z):
    # Multiply R(z)=z*coth(z/2) by sinh(z/2)/(z/2) >= 1. Both resulting
    # functions have series with rational coefficients in z^2. Use 13 terms
    # of each, then bound the two positive tails including the multiplier.
    upper = max_z**2
    sinh = [F(1, 4**i * factorial(2*i+1)) for i in range(13)]
    cosh = [F(1, 4**i * factorial(2*i)) for i in range(13)]
    coeffs = [F(0)] * (len(poly) + len(sinh) - 1)
    for i, p in enumerate(poly):
        for j, s in enumerate(sinh):
            coeffs[i+j] += p*s
    for i, c in enumerate(cosh):
        coeffs[i] -= 2*c
    next_cosh = upper**13 / (4**13 * factorial(26))
    next_sinh = next_cosh / 27
    tail = 2 * (2*next_cosh + 3*next_sinh)
    return bernstein_bound(coeffs, upper) + tail


def ln_interval(x):
    """Rational endpoints enclosing ln(x), x >= 1; 200 atanh terms."""
    assert x >= 1
    s = F(x-1, x+1)
    total = sum(2*s**(2*i+1) / (2*i+1) for i in range(200))
    tail = 2*s**401 / (401*(1-s*s))
    return total, total+tail


def check_split(value, lower, upper, tolerance):
    assert max(abs(value-lower), abs(value-upper)) < F(tolerance)


def sqrt2_libm_significand():
    # src/math/generic/sqrt.rs: the even- and odd-exponent paths are
    # distinct; x=2 reaches only RSQRT_TAB[0] and exponent 1023.
    def goldschmidt(width, reciprocal, root, final_set):
        for iteration in range(2):
            root = root * (reciprocal if iteration == 0 else factor) >> width
            if iteration == 1 and not final_set:
                root <<= 1
            factor = (3 << (width - 2)) - (root * reciprocal >> width)
            reciprocal = (reciprocal * factor >> width) << 1
            assert all(0 <= v < 2**width for v in (root, factor, reciprocal))
        return reciprocal, root

    reciprocal, _ = goldschmidt(32, 0xb451 << 16, 2 << 30, False)
    _, root = goldschmidt(64, reciprocal << 32, 2 << 62, True)
    significand = root >> 9
    # The source computes d0 and d1 modulo 2^64; the signed ranges
    # below justify using unbounded subtraction and its sign here.
    d0 = 2 * 2**104 - significand**2
    d1 = significand - d0
    assert 0 < d0 < 2**63 and -2**63 < d1 < 2**63
    return significand + (d1 < 0)


def main():
    log = exact_floats(LOG)
    pow_log = exact_floats(POW_LOG)
    exp_poly = (F(2), *exact_floats(POW_EXP))
    assert log_residual(log, 1, 2, F('0.171574')) < F('2.7e-18')
    assert log_residual(pow_log, 2, 3, F('0.102')) < F('4.2e-21')
    assert exp_residual(exp_poly, F('0.346574')) < F('2.1e-18')

    ln2_lo, ln2_hi = ln_interval(2)
    ln15_lo, ln15_hi = ln_interval(F(3, 2))
    ln10_lo, ln10_hi = ln_interval(10)
    a, b, c, d = exact_floats(LOG_SPLIT)
    e, f, g, h, j, k = exact_floats(POW_SPLIT)
    check_split(a+b, 1/ln10_hi, 1/ln10_lo, '2e-27')
    check_split(c+d, ln2_lo/ln10_hi, ln2_hi/ln10_lo, '3e-29')
    check_split(e+f, 2/(3*ln2_hi), 2/(3*ln2_lo), '3e-25')
    check_split(g+h, ln2_lo, ln2_hi, '2e-25')
    check_split(j+k, ln15_lo/ln2_hi, ln15_hi/ln2_lo, '8e-25')
    assert F('0.693') < ln2_lo <= ln2_hi < F('0.694')

    # For e = 923 or 924, the ratio Q(2^e)/2^1024 is the positive
    # tenth root of the exact power 2^(11e-10240). Compare tenth powers.
    max64 = F((2**53-1) * 2**971)
    for exponent, low, high, lower_r, upper_s in (
        (923, '0.002404', '0.002405', '0.667', '0.669'),
        (924, '0.005154', '0.005155', '1.433', '1.435'),
    ):
        p = 2**exponent
        assert (F(low)*max64)**10 < F(p**11) < (F(high)*max64)**10
        log_lo = exponent * ln2_lo/ln10_hi
        log_hi = exponent * ln2_hi/ln10_lo
        assert F(lower_r)*max64 < log_lo*F(low)*max64 + p - 1
        assert log_hi*F(high)*max64 + p < F(upper_s)*max64
        if exponent == 923:
            assert log_hi < 278

    # Independent exact rounding of the one special exponent: sqrt(2).
    # Its nearest binary64 integer significand on the 2^-52 grid follows
    # by squaring the midpoint; the native sweep checks the resulting word.
    n = isqrt(2 * 2**104)
    significand = n + (4 * 2 * 2**104 > (2*n+1)**2)
    assert significand == sqrt2_libm_significand() == int('16a09e667f3bcd', 16)
    print('C01_KERNEL_BOUNDS polynomial_residuals=certified split_constants=certified endpoints=certified sqrt2=3ff6a09e667f3bcd')


if __name__ == '__main__':
    main()
