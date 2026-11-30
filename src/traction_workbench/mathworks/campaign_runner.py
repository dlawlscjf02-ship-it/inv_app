"""Execute a preregistered decision plan with a locally chosen company harness adapter."""
from __future__ import annotations

import json
import hashlib
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from ..errors import InputValidationError
from ..files import load_json_file
from .fault_link import save_new_json
from .package import MATLAB_DIR, find_runtimes


def run_registered(plan, factory_file, output_dir, *, runtime="matlab", progress=None):
    """The user selects the adapter from this PC. Requests and plans cannot provide executable commands."""
    manifest = json.loads(plan["manifest_json"])
    if manifest["origin"] == "bench":
        raise InputValidationError("실물 시험은 등록한 카드를 실행한 뒤 계측 결과를 가져오세요.")
    if runtime == "octave" and manifest["origin"] != "synthetic_replay":
        raise InputValidationError("Octave는 합성 시험 카드 실행에 사용할 수 있습니다.")
    if not any(card.get("mapping") for card in manifest["cards"]):
        raise InputValidationError("시험할 카드를 편성하고 회사 하니스의 개정·포트·시험 ID를 연결하세요.")
    executable = next((r["path"] for r in find_runtimes() if r["kind"] == runtime), None)
    if executable is None:
        raise InputValidationError(f"이 PC의 PATH에서 {runtime} 실행 파일을 찾을 수 없습니다. 등록한 시험 카드를 회사 PC로 옮길 수 있습니다.")
    factory = Path(factory_file).resolve(strict=True)
    if factory.suffix.lower() != ".m" or not factory.is_file() or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", factory.stem):
        raise InputValidationError("회사에서 준비한 MATLAB 어댑터 팩토리 함수(.m)를 선택하세요.")
    folder = Path(tempfile.mkdtemp(prefix="campaign-", dir=Path(output_dir).resolve(strict=True)))
    plan_file, batch_file = folder / "plan.json", folder / "observations.json"
    log = folder / "runtime.log"
    save_new_json(plan, plan_file)
    driver = MATLAB_DIR / "+twb" / "runDecisionCampaign.m"
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()
    before = {"factory_sha256": digest(factory), "driver_sha256": digest(driver)}
    # Paths travel as environment strings. Only the selected MATLAB function can be invoked.
    env = dict(os.environ, TWB_ADAPTER_DIR=str(factory.parent), TWB_CAMPAIGN_FACTORY=factory.stem,
               TWB_PACKAGE_DIR=str(MATLAB_DIR.resolve()), TWB_DECISION_PLAN=str(plan_file), TWB_DECISION_OUTPUT=str(batch_file))
    cmd = ("addpath(getenv('TWB_ADAPTER_DIR')); addpath(getenv('TWB_PACKAGE_DIR')); "
           "p=getenv('TWB_DECISION_PLAN'); f=getenv('TWB_CAMPAIGN_FACTORY'); "
           "assert(strcmp(which(f),fullfile(getenv('TWB_ADAPTER_DIR'),[f '.m']))); "
           "a=feval(f,p); twb.runDecisionCampaign(p,a,getenv('TWB_DECISION_OUTPUT'));")
    argv = [executable, "-batch", cmd] if runtime == "matlab" else [executable, "--quiet", "--no-gui", "--norc", "--eval", cmd]
    with log.open("wb") as stream:
        with subprocess.Popen(argv, cwd=folder, env=env, stdout=stream, stderr=subprocess.STDOUT) as proc:
            try:
                while proc.poll() is None:
                    if progress:
                        progress(.15, str(log), until=.90)
                    time.sleep(.25)
            except BaseException:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                raise
    if proc.returncode != 0 or not batch_file.is_file():
        raise InputValidationError(f"시험 실행이 완료되지 않았습니다. 실행 코드 {proc.returncode} · {log}")
    batch = load_json_file(batch_file)
    if batch.get("plan_sha256") != plan["plan_sha256"]:
        raise InputValidationError(f"시험 기록의 계획 SHA가 다릅니다. {batch_file}")
    if before != {"factory_sha256": digest(factory), "driver_sha256": digest(driver)}:
        raise InputValidationError(f"시험 중 어댑터 또는 드라이버 파일이 변경되었습니다. 원시 결과를 확인하세요. {batch_file}")
    save_new_json({"plan_sha256": plan["plan_sha256"], "runtime_kind": runtime, "runtime_version": batch.get("runtime"),
                   "factory": factory.name, **before, "observations_sha256": digest(batch_file)},
                  folder / "execution.json")
    return batch_file, batch
