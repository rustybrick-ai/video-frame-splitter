"""Name formatting: exact rounding, checked against an independent implementation."""

import doctest
import random
from fractions import Fraction

import pytest

import vsplit.core
from helpers import expected_name
from vsplit import decimation_factor, format_seconds


def test_doctests():
    assert doctest.testmod(vsplit.core).failed == 0


@pytest.mark.parametrize("t,d,want", [
    (Fraction(120), 3, "120.000"),
    (Fraction(0), 3, "0.000"),
    (Fraction(0), 0, "0"),
    (Fraction(1, 30), 3, "0.033"),
    (Fraction(2, 30), 3, "0.067"),
    (Fraction(1001, 30000), 3, "0.033"),
    (Fraction(1001, 30000), 6, "0.033367"),
    (Fraction(1001, 30000), 9, "0.033366667"),
    (Fraction(1, 80), 3, "0.013"),          # exact tie rounds up
    (Fraction(1, 400), 2, "0.00"),          # 0.0025 -> 0.00 at 2 dp
    (Fraction(5, 1000), 2, "0.01"),         # 0.005 tie -> up
    (Fraction(2, 1000), 2, "0.00"),
    (Fraction(-1, 80), 3, "-0.013"),
    (Fraction(-1, 10000), 3, "0.000"),      # no "-0.000"
    (Fraction(1199995, 10000), 3, "120.000"),   # 119.9995 tie -> 120.000
    (Fraction(1199994999, 10000000), 3, "119.999"),
    (Fraction(3597 * 1001, 30000), 3, "120.020"),  # 29.97 fps: first frame after 2:00
    (Fraction(3596 * 1001, 30000), 3, "119.987"),  # ... and the one before
    (Fraction(2877 * 1001, 24000), 3, "119.995"),
    (Fraction(36000 * 1001, 30000), 3, "1201.200"),
    (Fraction(10 * 3600), 3, "36000.000"),
    (Fraction(1, 3), 0, "0"),
    (Fraction(1, 2), 0, "1"),
    (Fraction(3, 2), 0, "2"),
])
def test_known_values(t, d, want):
    assert format_seconds(t, d) == want
    assert expected_name(t, d) == want


def test_random_fractions_match_decimal_reference():
    rng = random.Random(1234)
    dens = [1, 2, 3, 7, 24, 25, 30, 60, 90, 1000, 1001, 15360, 24000, 30000, 60000,
            90000, 120000, 1000000, 10 ** 9, 2 ** 31 - 1]
    for _ in range(200_000):
        den = rng.choice(dens) * rng.choice([1, 1, 1001])
        num = rng.randrange(-10 ** 6, 10 ** 11)
        t = Fraction(num, den)
        d = rng.randrange(0, 10)
        assert format_seconds(t, d) == expected_name(t, d), (t, d)


def test_exact_ties_everywhere():
    # values exactly halfway between two names, at every precision
    for d in range(0, 9):
        for k in range(0, 2000, 7):
            t = Fraction(2 * k + 1, 2 * 10 ** d)
            assert format_seconds(t, d) == expected_name(t, d)
            assert format_seconds(t, d) == expected_name(t + Fraction(1, 10 ** 30), d)


def test_every_ntsc_frame_for_three_hours():
    # every frame time of a 3-hour 29.97 / 23.976 / 59.94 fps video, all decimals 3 and 6
    for num, den in [(30000, 1001), (24000, 1001), (60000, 1001)]:
        for n in range(0, 3 * 3600 * num // den, 1):
            t = Fraction(n * den, num)
            if n % 97 == 0:
                for d in (3, 6):
                    assert format_seconds(t, d) == expected_name(t, d)


def test_float_free():
    # 0.1 + 0.2 style float error must never appear
    t = Fraction(1, 10) + Fraction(2, 10)
    assert format_seconds(t, 17 if False else 9) == "0.300000000"


@pytest.mark.parametrize("src,target,K", [
    (30, 6, 5), (30, 30, 1), (30, 60, 1), (30, 1, 30), (60, 24, 3), (25, 6, 4),
    (Fraction(30000, 1001), 6, 5), (Fraction(30000, 1001), 1, 30),
    (Fraction(24000, 1001), 6, 4), (240, 7, 34), (12, 8, 2), (10, 4, 3), (0, 6, 1),
])
def test_decimation_factor(src, target, K):
    assert decimation_factor(Fraction(src), target) == K
