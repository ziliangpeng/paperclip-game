#!/usr/bin/env python3
# owner: issue-43-A; trigger: requests/finish; purpose: independent exponent-1.1 native/reference replay.
"""Two-phase PCG-026 sweep requests and independently derived reference tables.

`requests DIRECTORY` emits deterministic requests only. A real build must run
`m2_c01_evaluator::native_processor_reference_sweep` against those requests.
`finish DIRECTORY SWEEP_OUTPUT PLATFORM --raw-output RAW_OUTPUT` validates the
native table and the private raw curve probe using independent Decimal bounds.
All new evidence belongs in staging; the historical fixtures remain immutable.
"""
from collections import Counter
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, localcontext
from fractions import Fraction
from pathlib import Path
import argparse
import hashlib
import json
import math
import re
import struct

if not __debug__:
    raise RuntimeError("the reference generator requires enabled assertions")

REPO = Path(__file__).resolve().parents[1]
SCHEMA = "m2-c01-processor-references-v2"
EXPONENT = Decimal("1.1")
PRECISIONS = (384, 512, 768)
RELATIVE_BUDGET = Fraction(1, 1 << 48)
GRID = Fraction(1, 10 ** 18)
UPPER = 1 << 923
OVERFLOW_MIDPOINT = (1 << 1024) - (1 << 970)
POSITIVE_INFINITY_BITS = "7ff0000000000000"
MAX_FINITE_BITS = "7fefffffffffffff"
HISTORICAL = REPO / "tests/data/m2-c01-evaluator"


def hex64(value):
    return f"{value:016x}"


def digest_bytes(value):
    return hashlib.sha256(value).hexdigest()


def file_sha(path):
    return digest_bytes(Path(path).read_bytes())


def write_bytes(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        before = path.read_bytes()
        path.write_bytes(payload)
        assert path.read_bytes() == payload
        return digest_bytes(before), digest_bytes(payload)
    path.write_bytes(payload)
    assert path.read_bytes() == payload
    return None, digest_bytes(payload)


def float_bits(value):
    return hex64(struct.unpack(">Q", struct.pack(">d", value))[0])


def from_bits(bits):
    return struct.unpack(">d", struct.pack(">Q", int(bits, 16)))[0]


def decimal_float(bits):
    return Decimal.from_float(from_bits(bits))


def scaled_to_amount(value):
    negative = value < 0
    magnitude = abs(int(value))
    text = str(magnitude).rjust(19, "0")
    result = ("-" if negative else "") + text[:-18] + "." + text[-18:]
    return result.rstrip("0").rstrip(".") if "." in result else result


def trunc_grid(value):
    # Decimal multiplication honors context precision; the Amount contract
    # instead converts the exact binary dyadic ratio once. Do integer math here.
    numerator, denominator = value.as_integer_ratio()
    magnitude = (abs(numerator) * 10 ** 18) // denominator
    return magnitude if numerator >= 0 else -magnitude


def curve_bounds(value, digits):
    """Enclose the real log10, 11/10 power, and composite at exact x >= 1.

    Decimal ln/log10/exp are correctly rounded to nearest; neighboring values
    enclose each result. Arithmetic that combines these bounds rounds outward.
    Direct Decimal power cross-checks the ln/exp method but supplies no bound.
    """
    assert value >= 1
    if value == 1:
        return ((Decimal(0), Decimal(0)), (Decimal(1), Decimal(1)),
                (Decimal(0), Decimal(0)))
    with localcontext() as ctx:
        ctx.prec = digits
        ctx.rounding = ROUND_HALF_EVEN
        log10 = value.log10()
        ln = value.ln()
        direct = value ** EXPONENT
        below_log, above_log = log10.next_minus(), log10.next_plus()
        below_ln, above_ln = ln.next_minus(), ln.next_plus()
        ctx.rounding = ROUND_FLOOR
        lower_exponent = below_ln * EXPONENT
        ctx.rounding = ROUND_CEILING
        upper_exponent = above_ln * EXPONENT
        ctx.rounding = ROUND_HALF_EVEN
        lower_power = lower_exponent.exp().next_minus()
        upper_power = upper_exponent.exp().next_plus()
        assert lower_power <= direct <= upper_power, (str(value), digits, "independent power cross-check")
        ctx.rounding = ROUND_FLOOR
        lower_composite = below_log * lower_power + value - 1
        ctx.rounding = ROUND_CEILING
        upper_composite = above_log * upper_power + value - 1
    return ((below_log, above_log), (lower_power, upper_power), (lower_composite, upper_composite))


def conversion_expected(numerator, denominator):
    if numerator < 0 or denominator <= 0:
        return {"error": "InvalidDomain"}
    exact = Fraction(numerator, denominator)
    # The tie rounds to the even significand of 2^1024, not f64::MAX.
    if exact >= OVERFLOW_MIDPOINT:
        return {"error": "NonFinite"}
    rounded = float(exact)
    assert math.isfinite(rounded)
    return {"bits": float_bits(rounded)}


def grid_relation(bits, target, nearest_bits):
    exact = Fraction(decimal_float(bits))
    side = "below" if exact < target else "above" if exact > target else "exact"
    return {
        "exact_grid_target": str(target),
        "dyadic_vs_grid_target": side,
        "is_exact_grid_target": side == "exact",
        "is_nearest_binary64_to_grid_target": bits == nearest_bits,
    }

def requests(directory):
    directory = Path(directory).resolve()
    assert directory != HISTORICAL.resolve(), "use a staging directory, not historical fixtures"
    directory.mkdir(parents=True, exist_ok=True)
    entries = []
    tests = []
    ids = set()

    def stage(identifier, numerator, denominator=1, kind="seeded"):
        assert identifier not in ids, identifier
        ids.add(identifier)
        entries.append({"op": "stages", "numerator": str(numerator), "denominator": str(denominator)})
        tests.append({"id": identifier, "kind": kind, "index": len(entries) - 1,
                      "input_numerator": str(numerator), "input_denominator": str(denominator)})

    for n in range(1, 65):
        stage(f"small-{n}", n)
    for exponent in [2, 3, 5, 10, 20, 50, 100, 150, 200, 250, 277, 278]:
        stage(f"decimal-power-{exponent}", 10 ** exponent)
    for exponent in [1, 2, 3, 4, 5, 9, 10, 19, 20, 31, 32, 51, 52, 53, 54,
                     63, 64, 99, 100, 127, 128, 199, 200, 255, 256, 399, 400,
                     511, 512, 767, 768, 900, 901, 910, 911, 912, 913, 914,
                     915, 916, 917, 918, 919, 920, 921, 922, 923]:
        stage(f"binary-power-{exponent}", 1 << exponent)
    for offset in [-2, -1, 0, 1, 2, 3, 4, 5, 6, 7]:
        stage(f"binary53-{offset:+d}", (1 << 53) + offset, kind="binary53-tie")
    for offset in [1, 2, 3, 4, 5, 6, 7, 8, 9]:
        stage(f"binary54-{offset}", (1 << 54) + offset, kind="binary53-tie")
    for numerator, denominator in [(0, 1), (-1, 1), (1, 2), (3, 2), (2, 0), (2, -1)]:
        stage(f"invalid-{numerator}-{denominator}", numerator, denominator, kind="nonpositive-nonintegral")
    for offset, label in [(-2, "below-2"), (-1, "below-1"), (0, "on"), (1, "above-1")]:
        stage(f"domain-{label}", UPPER + offset, kind="domain-boundary")

    # Decimal mantissa plus power-of-two exponent is independent of host floats.
    state = 0xC01A11
    eligible = range(872)
    for index in range(240):
        state = (1664525 * state + 1013904223) & 0xFFFFFFFF
        mantissa = 10 ** 15 + state * 2_097_153 + index
        mantissa += mantissa % 10
        exponent = eligible[(index * 37 + 11) % len(eligible)]
        numerator = mantissa << exponent
        stage(f"seeded-{index:03d}-e{exponent % 10}", numerator,
              kind="seeded-mantissa-exponent-remainder")

    def direct(identifier, numerator, denominator=1, kind="conversion"):
        entries.append({"op": "convert", "numerator": str(numerator), "denominator": str(denominator)})
        tests.append({"id": identifier, "kind": kind, "index": len(entries) - 1,
                      "input_numerator": str(numerator), "input_denominator": str(denominator)})

    for exponent in [307, 308, 309, 400, 1000]:
        direct(f"conversion-10e{exponent}", 10 ** exponent)
    for numerator, denominator in [(1, 2), (3, 2), (-1, 4), (7, 3), (2, 0)]:
        direct(f"conversion-{numerator}-{denominator}", numerator, denominator,
               kind="conversion-nonintegral-nonfinite")

    def amount(identifier, bits, kind="grid", target=None, nearest_bits=None):
        entries.append({"op": "amount", "bits": hex64(bits)})
        row = {"id": identifier, "kind": kind, "index": len(entries) - 1, "input_bits": hex64(bits)}
        if target is not None:
            row.update({"grid_target": str(target), "grid_center_bits": hex64(nearest_bits)})
        tests.append(row)

    for identifier, value in [("zero", 0.0), ("min-subnormal", 5e-324), ("one", 1.0),
                                ("one-tenth", 0.1), ("max", float.fromhex("0x1.fffffffffffffp+1023"))]:
        base_bits = struct.unpack(">Q", struct.pack(">d", value))[0]
        for offset, label in [(-1, "below"), (0, "on"), (1, "above")]:
            if base_bits + offset >= 0:
                target = {"zero": Fraction(0), "one": Fraction(1), "one-tenth": Fraction(1, 10)}.get(identifier)
                kind = ("ordinary-binary-neighbors" if target is None else
                        "exact-dyadic-grid" if Fraction(value) == target else "nearest-dyadic-to-grid")
                amount(f"{identifier}-{label}", base_bits + offset, kind, target, base_bits)
    for identifier, value in [("grid-1", GRID), ("grid-2", 2 * GRID),
                                ("grid-17", 17 * GRID), ("grid-big", Fraction(10 ** 100))]:
        bits = int(float_bits(float(value)), 16)
        for offset, label in [(-1, "below"), (0, "on"), (1, "above")]:
            amount(f"{identifier}-{label}", bits + offset, "nearest-dyadic-to-grid", value, bits)
    for identifier, bits in [("positive-infinity", 0x7ff0000000000000),
                              ("negative-infinity", 0xfff0000000000000),
                              ("nan", 0x7ff8000000000000),
                              ("negative", 0xbff0000000000000)]:
        amount(identifier, bits, kind="negative-nonfinite")

    for offset, label in [(-1, "below"), (0, "on"), (1, "above")]:
        direct(f"overflow-midpoint-{label}", OVERFLOW_MIDPOINT + offset, kind="binary64-overflow-midpoint")
    # 2^-18 is exactly on the 10^-18 grid: 2^-18 * 10^18 = 5^18.
    target = Fraction(1, 1 << 18)
    bits = int(float_bits(float(target)), 16)
    for offset, label in [(-1, "below"), (0, "on"), (1, "above")]:
        amount(f"dyadic-grid-{label}", bits + offset, "exact-dyadic-grid", target, bits)

    request_bytes = ("".join(json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n"
                            for entry in entries)).encode()
    request_before, request_after = write_bytes(directory / "sweep.requests", request_bytes)
    tests_path = directory / "sweep.index.json"
    write_bytes(tests_path, (json.dumps(tests, indent=2, sort_keys=True) + "\n").encode())
    metadata = {
        "schema_version": SCHEMA, "precision_schedule_digits": PRECISIONS,
        "exponent_numerator": 11, "exponent_denominator": 10,
        "domain": {"lower": 1, "upper_exact": str(UPPER), "upper_expression": "2^923",
                   "meaning": "conservative finite-evaluator test domain"},
        "seed": state, "request_count": len(entries),
        "generator_file": "tests/generate_m2_c01_references.py",
        "generator_sha256": file_sha(Path(__file__).resolve()),
        "evaluator_file": "src/game/evaluator.rs", "evaluator_sha256": file_sha(REPO / "src/game/evaluator.rs"),
        "requests_file": "sweep.requests", "requests_sha256": request_after,
        "request_index_sha256": file_sha(tests_path),
        "requests_before_sha256": request_before, "requests_idempotent": request_before == request_after,
        "coverage": {
            "small_integers_1_64": 64, "seeded_samples": 240,
            "binary53_and_ties_even": True, "domain_boundary": True,
            "wide_mantissa_exponent_and_all_denominator10_remainder_classes": True,
            "exact_and_nearest_dyadic_grid_neighbors": True,
            "exact_binary64_overflow_midpoint_neighbors": True,
            "raw_finite_input_log_and_power_multiply_to_positive_infinity": True,
            "negative_nonfinite_nonintegral": True,
            "cumulative_exact_to_composite_error_bound": True,
            "explicit_source_indeterminate_floor_or_ceiling_relation": True,
            "native_repeated_bit_amount_identity": True,
        },
    }
    write_bytes(directory / "generation.json", (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode())
    print(f"REQUESTS count={len(entries)} sha256={request_after}")


def native_lines(payload, prefix):
    return [line for line in payload.decode().splitlines() if line.startswith(f"{prefix} ")]


def checked_bits(text):
    assert re.fullmatch(r"[0-9a-f]{16}", text), text
    return text


def read_row(request, line):
    op = request["op"]
    key = (request["bits"],) if op == "amount" else (request["numerator"], request["denominator"])
    fields = line.split(" ")
    assert fields[:2 + len(key)] == ["NATIVE_C01", op, *key], (request, line)
    status, *values = fields[2 + len(key):]
    if status == "ERR":
        (variant,) = values
        return {"error": variant}
    assert status == "OK", (request, line)
    if op == "convert":
        (bits,) = values
        return {"bits": checked_bits(bits)}
    if op == "amount":
        (amount,) = values
        return {"amount": amount}
    assert op == "stages", op
    binary, logarithm, power, composite, amount = values
    return {"bits": list(map(checked_bits, [binary, logarithm, power, composite])), "amount": amount}


def scientific(value, digits=32):
    with localcontext() as ctx:
        ctx.prec = digits
        ctx.rounding = ROUND_CEILING
        return format(Decimal(value.numerator) / value.denominator, "E")


def relative_error_range(bounds, native):
    lower, upper = map(Fraction, bounds)
    if lower == upper == 0:
        assert native == 0
        return Fraction(0), Fraction(0)
    assert 0 < lower <= upper
    left = abs(native / lower - 1)
    right = abs(native / upper - 1)
    return (Fraction(0) if lower <= native <= upper else min(left, right), max(left, right))


def verify_upper(lower, upper, budget, test_id, metric):
    assert lower <= budget, (test_id, metric, scientific(lower), scientific(budget))
    return upper <= budget


def ceiling(value):
    return -(-value.numerator // value.denominator)


def stage_enclosures(exact_value, binary_input, native_values, native_grid, test_id):
    amount = native_grid * GRID
    previous = None
    for digits in PRECISIONS:
        exact_bounds = ((exact_value, exact_value), *curve_bounds(exact_value, digits))
        binary_bounds = ((binary_input, binary_input), *curve_bounds(binary_input, digits))
        all_bounds = exact_bounds + binary_bounds
        if previous is not None:
            assert all(max(old[0], new[0]) <= min(old[1], new[1])
                       for old, new in zip(previous, all_bounds, strict=True)), (test_id, digits, "disjoint bounds")
        error_rows = []
        budget_certified = True
        for basis, bounds in [("exact", exact_bounds), ("binary", binary_bounds)]:
            for stage, interval, observed in zip(STAGES, bounds, native_values, strict=True):
                lower_error, upper_error = relative_error_range(interval, observed)
                budget_certified &= verify_upper(lower_error, upper_error, RELATIVE_BUDGET,
                                                  test_id, f"{basis}:{stage}")
                error_rows.append((basis, stage, upper_error))
        lower, upper = map(Fraction, exact_bounds[-1])
        # Enclose |Amount - R| - 2^-48 R. Its maximum occurs at an endpoint.
        combined = [abs(amount - bound) - bound * RELATIVE_BUDGET for bound in (lower, upper)]
        combined_lower = -amount * RELATIVE_BUDGET if lower <= amount <= upper else min(combined)
        budget_certified &= verify_upper(combined_lower, max(combined), GRID, test_id, "combined error")

        lower_units, upper_units = lower / GRID, upper / GRID
        possible_floor = [lower_units // 1, upper_units // 1]
        possible_ceil = [ceiling(lower_units), ceiling(upper_units)]
        continuous_envelope = [lower_units * (1 - RELATIVE_BUDGET), upper_units * (1 + RELATIVE_BUDGET)]
        floor_envelope = [value // 1 for value in continuous_envelope]
        ceil_envelope = [ceiling(value) for value in continuous_envelope]
        relation = ("determinate" if lower != 0 and floor_envelope[0] == floor_envelope[1]
                    and ceil_envelope[0] == ceil_envelope[1] else "indeterminate")
        source_resolved = possible_floor[0] == possible_floor[1] and possible_ceil[0] == possible_ceil[1]
        # Always cross-check successive precisions. Retry unsolved source or
        # budget decisions; an unresolved grid stays explicitly indeterminate.
        if previous is not None and budget_certified and (source_resolved or digits == PRECISIONS[-1]):
            assert source_resolved or relation == "indeterminate", test_id
            return {
                "precision_digits": digits,
                "reference_intervals": {stage: [format(x, "E") for x in bounds]
                                        for stage, bounds in zip(STAGES, exact_bounds, strict=True)},
                "binary_input_reference_composite_interval": [format(x, "E") for x in binary_bounds[-1]],
                "source_floor_grid_range": list(map(str, possible_floor)),
                "source_ceil_grid_range": list(map(str, possible_ceil)),
                "adjacent_integer_relation": relation,
                "relative_error_upper_bounds": {
                    basis: {stage: scientific(upper) for actual, stage, upper in error_rows if actual == basis}
                    for basis in ["exact", "binary"]
                },
                "combined_absolute_error_within_relative_budget_plus_grid": True,
            }, error_rows
        previous = all_bounds
    raise AssertionError((test_id, "not certified at maximum Decimal precision"))


def raw_overflow(raw_output):
    payload = Path(raw_output).read_bytes()
    (line,) = native_lines(payload, "RAW_C01")
    prefix, binary, logarithm, power, product, status, error = line.split(" ")
    assert prefix == "RAW_C01" and (status, error) == ("ERR", "NonFinite"), line
    assert binary == float_bits(float(1 << 924)) and product == POSITIVE_INFINITY_BITS, line
    assert all(math.isfinite(from_bits(checked_bits(x))) and from_bits(x) > 0
               for x in [binary, logarithm, power]), line
    observed = [Fraction(decimal_float(bits)) for bits in (logarithm, power)]
    assert observed[0] * observed[1] > OVERFLOW_MIDPOINT, line
    for digits in PRECISIONS[:2]:
        log_bounds, power_bounds, (lower, upper) = curve_bounds(decimal_float(binary), digits)
        assert lower > decimal_float(MAX_FINITE_BITS) and upper.is_finite(), line
        for bounds, value in zip((log_bounds, power_bounds), observed, strict=True):
            assert relative_error_range(bounds, value)[1] <= RELATIVE_BUDGET, line
    return {"row": line, "raw_output_sha256": digest_bytes(payload),
            "raw_canonical_sha256": digest_bytes((line + "\n").encode())}


STAGES = ("input", "log10", "power", "composite")


def finish(directory, sweep_output, platform, raw_output):
    directory = Path(directory).resolve()
    assert directory != HISTORICAL.resolve(), "use a staging directory, not historical fixtures"
    native_bytes = Path(sweep_output).read_bytes()
    lines = native_lines(native_bytes, "NATIVE_C01")
    request_path = directory / "sweep.requests"
    index_path = directory / "sweep.index.json"
    staged_requests = [json.loads(line) for line in request_path.read_text().splitlines()]
    tests = json.loads(index_path.read_text())
    metadata = json.loads((directory / "generation.json").read_text())
    assert (metadata["requests_sha256"] == file_sha(request_path)
            and metadata["request_index_sha256"] == file_sha(index_path)
            and metadata["generator_sha256"] == file_sha(Path(__file__))
            and metadata["evaluator_sha256"] == file_sha(REPO / "src/game/evaluator.rs")), "staging provenance mismatch"
    assert len(lines) == len(tests) == len(staged_requests) == metadata["request_count"] > 0
    assert len({case["id"] for case in tests}) == len(tests)

    tables = {"stages": [], "convert": [], "amount": []}
    max_errors = {}
    precision_counts = Counter()
    relation_counts = Counter()
    for i, (test, request, line) in enumerate(zip(tests, staged_requests, lines, strict=True)):
        assert test["index"] == i
        op = request["op"]
        native = read_row(request, line)
        row = {k: v for k, v in test.items() if k != "index"}
        tables[op].append(row)
        if op == "amount":
            bits = test["input_bits"]
            assert bits == request["bits"]
            value = from_bits(bits)
            if not math.isfinite(value):
                expected = {"error": "NonFinite"}
            elif value < 0:
                expected = {"error": "InvalidDomain"}
            else:
                grid = trunc_grid(decimal_float(bits))
                expected = {"amount": scaled_to_amount(grid)}
                row["grid_integer"] = str(grid)
                if "grid_target" in test:
                    target = Fraction(test["grid_target"])
                    nearest = float_bits(float(target))
                    assert nearest == test["grid_center_bits"] and (target / GRID).denominator == 1
                    row.update(grid_relation(bits, target, nearest))
            assert native == expected, (test["id"], expected, native)
            row.update(expected)
            continue

        assert test["input_numerator"] == request["numerator"] and test["input_denominator"] == request["denominator"]
        numerator, denominator = int(request["numerator"]), int(request["denominator"])
        if op == "convert":
            expected = conversion_expected(numerator, denominator)
            assert native == expected, (test["id"], expected, native)
            row.update(expected)
            continue

        assert op == "stages"
        exact = Fraction(numerator, denominator) if denominator > 0 else None
        error = ("InvalidDomain" if exact is None or exact.denominator != 1 or exact < 1 else
                 "OutsideProcessorDomain" if exact > UPPER else None)
        if error is not None:
            assert native == {"error": error}, (test["id"], error, native)
            row["error"] = error
            continue
        expected_input_bits = conversion_expected(numerator, denominator)["bits"]
        assert "error" not in native and native["bits"][0] == expected_input_bits, (test["id"], native)
        assert all(math.isfinite(from_bits(bits)) and from_bits(bits) >= 0 for bits in native["bits"]), test["id"]
        if exact == 1:
            assert native["bits"] == [expected_input_bits, hex64(0), float_bits(1.0), hex64(0)], test["id"]
        numeric = [decimal_float(bits) for bits in native["bits"]]
        grid = trunc_grid(numeric[-1])
        amount = scaled_to_amount(grid)
        assert native["amount"] == amount, (test["id"], native["amount"], amount)
        result, errors = stage_enclosures(Decimal(exact.numerator), numeric[0], list(map(Fraction, numeric)), grid, test["id"])
        row.update(result)
        row.update({"input_float_bits": expected_input_bits, "native_stage_bits": dict(zip(STAGES, native["bits"], strict=True)),
                    "expected_amount": amount, "native_grid_integer": str(grid),
                    "quantization_only_after_final_composite": True})
        precision_counts[result["precision_digits"]] += 1
        relation_counts[result["adjacent_integer_relation"]] += 1
        for basis, stage, upper in errors:
            key = f"{basis}_input_to_{stage}"
            if key not in max_errors or upper > max_errors[key][0]:
                max_errors[key] = upper, test["id"]

    by_id = {row["id"]: row for rows in tables.values() for row in rows}
    assert sum(relation_counts.values()) == 384
    assert relation_counts["indeterminate"] > 0
    assert "native_stage_bits" in by_id["domain-on"]
    assert by_id["domain-above-1"]["error"] == "OutsideProcessorDomain"
    assert by_id["small-2"]["adjacent_integer_relation"] == "indeterminate"
    assert by_id["overflow-midpoint-below"]["bits"] == MAX_FINITE_BITS
    assert all(by_id[f"overflow-midpoint-{label}"]["error"] == "NonFinite" for label in ("on", "above"))
    for label in ("below", "on", "above"):
        row = by_id[f"dyadic-grid-{label}"]
        assert row["dyadic_vs_grid_target"] == ("exact" if label == "on" else label)
    assert by_id["grid-1-on"]["is_nearest_binary64_to_grid_target"]
    assert by_id["grid-1-on"]["dyadic_vs_grid_target"] == "above"

    historical = native_lines((HISTORICAL / "sweep.native").read_bytes(), "NATIVE_C01")
    assert len(historical) == 432
    assert not (Counter(historical) - Counter(lines)), "a historical native row differs or is missing"
    raw = raw_overflow(raw_output)
    maxima = {metric: {"id": ident, "upper_bound": scientific(value)}
              for metric, (value, ident) in max_errors.items()}
    canonical = ("\n".join(lines) + "\n").encode()
    provenance = {
        "generator_sha256": metadata["generator_sha256"], "evaluator_sha256": metadata["evaluator_sha256"],
        "requests_sha256": metadata["requests_sha256"], "request_index_sha256": metadata["request_index_sha256"],
        "native_sweep_sha256": digest_bytes(canonical), "native_output_sha256": digest_bytes(native_bytes),
        "native_observation": platform, "raw_overflow": raw,
        "historical_native_sha256": file_sha(HISTORICAL / "sweep.native"),
        "historical_native_rows_matched": len(historical),
        "method": "Outward Decimal log10 and ln*11/10 exp enclosures at successive precisions; independent direct power cross-check; exact dyadic grid and Fraction error bounds",
    }
    references = {
        "schema_version": SCHEMA, "precision_schedule_digits": PRECISIONS,
        "exponent_numerator": 11, "exponent_denominator": 10,
        "relative_error_budget": str(RELATIVE_BUDGET), "domain_upper_exact": str(UPPER),
        "stages": tables["stages"], "conversions": tables["convert"], "amount": tables["amount"],
        "coverage": metadata["coverage"], "provenance": provenance,
    }
    reference_bytes = (json.dumps(references, indent=2, sort_keys=True) + "\n").encode()
    _, native_sha = write_bytes(directory / "sweep.native", canonical)
    references_before, references_sha = write_bytes(directory / "references.json", reference_bytes)
    metadata.update(provenance)
    metadata.update({
        "references_file": "references.json", "references_sha256": references_sha,
        "references_idempotent": references_before == references_sha,
        "native_sweep_file": "sweep.native", "maximum_relative_error_upper_bounds": maxima,
        "valid_stages": sum(relation_counts.values()), "precision_counts": dict(precision_counts),
        "determinate_count": relation_counts["determinate"], "indeterminate_count": relation_counts["indeterminate"],
        "combined_error_bound_violations": 0,
    })
    write_bytes(directory / "generation.json", (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode())
    print(f"FINISH valid={metadata['valid_stages']} references_sha256={references_sha} native_sha256={native_sha}")
    print(f"C01_ORACLE {json.dumps(metadata, sort_keys=True)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("requests", "finish"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("sweep_output", type=Path, nargs="?")
    parser.add_argument("platform", nargs="?")
    parser.add_argument("--raw-output", type=Path)
    args = parser.parse_args()
    if args.mode == "requests":
        assert args.sweep_output is None and args.platform is None and args.raw_output is None
        requests(args.directory)
    else:
        assert args.sweep_output is not None and args.platform and args.raw_output
        finish(args.directory, args.sweep_output, args.platform, args.raw_output)


if __name__ == "__main__":
    main()
