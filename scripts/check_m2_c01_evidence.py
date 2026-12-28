#!/usr/bin/env python3
# owner: paperclip-game maintainers
# trigger: Linux x86_64 Rust validation
# purpose: Bind current-head Processor native sweeps and independent checks to CI evidence.

"""Run the real locked Rust evaluator, then validate staged evidence with Decimal."""

import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory


REPO = Path(__file__).resolve().parents[1]
GENERATOR = "tests/generate_m2_c01_references.py"
PROOF = "tests/data/m2-c01-evaluator/check_kernel_bounds.py"
RAW_TEST = "game::evaluator::tests::processor_raw_composition_rejects_nonfinite_stages_without_domain_bypass"
SOURCE_FILES = (
    "Cargo.lock", "rust-toolchain.toml", GENERATOR, PROOF, "src/game/evaluator.rs",
    "tests/m2_c01_evaluator.rs", "tests/m2_c01_references.rs", "scripts/check_m2_c01_evidence.py",
    "tests/data/m2-c01-evaluator/references.json", "tests/data/m2-c01-evaluator/sweep.native",
    "tests/data/m2-c01-evaluator/sweep.requests", "tests/data/m2-c01-evaluator/sweep.index.json",
    "tests/data/m2-c01-evaluator/generation.json",
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(args, env=None):
    return subprocess.run(args, cwd=REPO, env=env, check=True, stdout=subprocess.PIPE).stdout


def log_output(payload):
    print(payload.decode(), end="", flush=True)


def main():
    host = f"{platform.system()} {platform.machine()}"
    if host != "Linux x86_64":
        raise SystemExit("Processor native evidence requires Linux x86_64")
    head = run(["git", "rev-parse", "HEAD"]).decode().strip()
    if os.environ.get("GITHUB_SHA", head) != head:
        raise SystemExit("Processor evidence checkout does not match the triggering SHA")
    run(["git", "diff", "--quiet", "HEAD", "--"])
    # Check each evidence input is tracked by HEAD, not an untracked substitute.
    source_hashes = {name: sha((REPO / name).read_bytes()) for name in SOURCE_FILES}
    for name, digest in source_hashes.items():
        if sha(run(["git", "show", f"HEAD:{name}"])) != digest:
            raise SystemExit(f"Processor evidence source differs from HEAD: {name}")

    tools = {"rustc": run(["rustc", "-Vv"]).decode().strip(),
             "cargo": run(["cargo", "-V"]).decode().strip(),
             "python": run(["python3", "--version"]).decode().strip()}
    commands = {}
    with TemporaryDirectory(prefix="paperclip-c01-") as directory:
        stage = Path(directory)
        generator = ["python3", "-B", GENERATOR]

        def record(name, args, env=None, display_env=None):
            result = run(args, env)
            display = [arg.replace(directory, "<staging>") for arg in args]
            commands[name] = {"argv": display, "env": display_env or {}, "exit": 0,
                              "stdout_sha256": sha(result)}
            return result

        log_output(record("requests", [*generator, "requests", directory]))
        sweep_args = ["cargo", "test", "--locked", "--test", "m2_c01_evaluator",
                      "native_processor_reference_sweep", "--", "--ignored", "--exact", "--nocapture"]
        sweep_env = {**os.environ, "C01_SWEEP_REQUESTS": str(stage / "sweep.requests")}
        sweep = record("sweep", sweep_args, sweep_env, {"C01_SWEEP_REQUESTS": "<staging>/sweep.requests"})
        sweep_output = stage / "sweep.stdout"
        sweep_output.write_bytes(sweep)
        raw_args = ["cargo", "test", "--locked", "--lib", RAW_TEST, "--", "--exact", "--nocapture"]
        raw = record("raw_overflow", raw_args)
        raw_output = stage / "raw.stdout"
        raw_output.write_bytes(raw)
        log_output(record("reference_replay", ["cargo", "test", "--locked", "--test",
                                                 "m2_c01_references", "--", "--nocapture"]))
        log_output(record("kernel_bounds", ["python3", "-B", PROOF]))
        log_output(record("decimal_oracle", [*generator, "finish", directory,
                                            str(sweep_output), host, "--raw-output", str(raw_output)]))
        generation = json.loads((stage / "generation.json").read_text())
        generated_hashes = {name: sha((stage / name).read_bytes()) for name in (
            "sweep.requests", "sweep.index.json", "sweep.native", "references.json", "generation.json",
        )}
        if (generated_hashes["sweep.native"] != generation["native_sweep_sha256"]
                or generated_hashes["references.json"] != generation["references_sha256"]
                or generated_hashes["sweep.requests"] != generation["requests_sha256"]
                or generated_hashes["sweep.index.json"] != generation["request_index_sha256"]
                or source_hashes[GENERATOR] != generation["generator_sha256"]
                or source_hashes["src/game/evaluator.rs"] != generation["evaluator_sha256"]
                or source_hashes["tests/data/m2-c01-evaluator/sweep.native"] != generation["historical_native_sha256"]
                or commands["sweep"]["stdout_sha256"] != generation["native_output_sha256"]
                or commands["raw_overflow"]["stdout_sha256"] != generation["raw_overflow"]["raw_output_sha256"]):
            raise SystemExit("Processor evidence hash mismatch")
        log_output((stage / "sweep.native").read_bytes())
        print(generation["raw_overflow"]["row"], flush=True)
        print("NATIVE_M2_C01_EVALUATOR_EVIDENCE " + json.dumps({
            "head": head, "host": host, "tools": tools, "source_sha256": source_hashes,
            "commands": commands, "staged_sha256": generated_hashes,
            "raw_canonical_sha256": generation["raw_overflow"]["raw_canonical_sha256"],
            "historical_native_rows_matched": generation["historical_native_rows_matched"],
        }, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
