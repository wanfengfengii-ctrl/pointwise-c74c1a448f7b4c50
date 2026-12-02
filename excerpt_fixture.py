import base64
import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import RemoteDisconnected
from pathlib import Path
from tempfile import TemporaryDirectory

from app.excerpt.config import keygen
from app.excerpt.protocol import crop_transfer
from app.listening.runtime import post_json, running_service, running_verifier
from app.recordings.storage import transaction
from tests.support import Controls


FIXTURE = Path(__file__).resolve().parent / "examples" / "excerpt_day.json"
REPO_ROOT = Path(__file__).resolve().parent


def request(port, route, expected_status=200, **body):
    status, result = post_json(port, route, body)
    if status != expected_status:
        raise RuntimeError(f"{route} expected {expected_status}, got {status}: {result}")
    return result


def seed(port, fixture):
    originals = {
        label: request(port, "/intake", **record)["source_id"]
        for label, record in fixture["recordings"].items()
    }
    clips = [
        {"source_id": originals[item["recording"]], "start": item["start"], "end": item["end"]}
        for item in fixture["clips"]
    ]
    proof = request(port, "/proof", clips=clips)
    if (proof["audio_b64"], proof["provenance"]) != (fixture["audio_b64"], clips):
        raise RuntimeError(f"unexpected proof: {proof}")
    revision = request(port, "/publish", programme=fixture["programme"], proof_id=proof["proof_id"])
    opened = request(port, "/open", request_id=fixture["open_request_id"], revision_id=revision["revision_id"])
    return {"receipt": opened["receipt"], "clips": clips, "sources": originals}


@contextmanager
def isolated_checker(start, verifier_config, former_station_dir):
    """Run a receiver factory with a separate, configuration-only workspace."""
    if Path(former_station_dir).exists():
        raise RuntimeError("remove the temporary issuer workspace before starting the checker")
    with TemporaryDirectory(prefix="radio-receiver-") as work:
        config_path = Path(work) / "verifier.config"
        config_path.write_bytes(verifier_config)
        with start(config_path) as port:
            yield port


def check_v1():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    controls = Controls()
    observed = []
    with TemporaryDirectory(prefix="radio-excerpt-") as work:
        data_dir = Path(work) / "station"
        with running_service(data_dir, drop_reply=controls.drop_reply) as port:
            case = seed(port, fixture)
            receipt = case["receipt"]
            session_id = receipt["session_id"]
            for window in fixture["windows"]:
                start, end = window["start"], window["end"]
                item = request(port, "/range", session_id=session_id, start=start, end=end)
                text = base64.b64decode(item["audio_b64"], validate=True).decode("ascii")
                actual = (item["session_id"], item["start"], item["end"], item["total"], text)
                if actual != (session_id, start, end, receipt["total"], window["ascii"]):
                    raise RuntimeError(f"unexpected fixed range: {actual}")
                observed.append({"start": start, "end": end, "ascii": text})
            controls.drop_once("/close", None)
            try:
                request(port, "/close", session_id=session_id)
            except RemoteDisconnected:
                pass
            else:
                raise RuntimeError("close result was supposed to be lost")
        with running_service(data_dir) as port:
            archived = request(port, "/lookup", kind="open", request_id=fixture["open_request_id"])
            handover = {"session_id": session_id, "revision_id": receipt["revision_id"],
                        "receipt": receipt, "provenance": case["clips"]}
            recovered = request(port, "/close", session_id=session_id)
            if archived.get("handover") != handover or recovered != {"status": "closed", "handover": handover}:
                raise RuntimeError(f"unexpected close replay: {archived}, {recovered}")
            request(port, "/range", 409, session_id=session_id, start=1, end=2)
    print(json.dumps({"ranges": observed, "handover_recovered": True}, ensure_ascii=False))


def _crop_cli(package, start, end):
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "app.listening.runtime", "excerpt-crop",
         "--start", str(start), "--end", str(end)],
        cwd=REPO_ROOT, input=json.dumps(package),
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"excerpt-crop failed ({proc.returncode}): {proc.stderr}")
    return json.loads(proc.stdout)


def check_joint():
    """摘样联合请求核验：签出/复领/裁短/离线核收/串单篡改/闭听清单/竞态。"""
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    controls = Controls()
    with TemporaryDirectory(prefix="radio-excerpt-joint-") as work:
        work = Path(work)
        station_dir = work / "station"
        issuer_config = work / "issuer.config.json"
        verifier_config = work / "receiver" / "verifier.config.json"
        keygen(issuer_config, verifier_config)

        with running_service(
            station_dir,
            checkpoint=controls.checkpoint,
            drop_reply=controls.drop_reply,
            issuer_config=issuer_config,
        ) as port:
            case = seed(port, fixture)
            receipt = case["receipt"]
            session_id = receipt["session_id"]
            sources = case["sources"]

            # 同窗签两张，摘样号各自唯一；同号同参复领原响应（含原包）。
            first = request(port, "/excerpt-issue", request_id="joint-one",
                            session_id=session_id, start=0, end=6)
            second = request(port, "/excerpt-issue", request_id="joint-two",
                             session_id=session_id, start=0, end=6)
            if first["excerpt_id"] == second["excerpt_id"]:
                raise RuntimeError("same window must get distinct excerpt ids")
            if request(port, "/excerpt-issue", request_id="joint-one",
                      session_id=session_id, start=0, end=6) != first:
                raise RuntimeError("same request must replay the original response")
            request(port, "/excerpt-issue", 409, request_id="joint-one",
                   session_id=session_id, start=0, end=5)
            request(port, "/excerpt-issue", 404, request_id="joint-unknown",
                   session_id="no-such-session", start=0, end=1)
            for bad in ((1, 1), (0, 4097), (-1, 2), (0, 8)):
                request(port, "/excerpt-issue", 400, request_id=f"bad-{bad[0]}-{bad[1]}",
                       session_id=session_id, start=bad[0], end=bad[1])

            # 交班员离线裁出三个子段；其中 [1,2) 与 [4,5) 都是同一个 A[1,2) 的 B。
            transfer_b1 = crop_transfer(first["package"], 1, 2)
            transfer_b4 = crop_transfer(first["package"], 4, 5)
            transfer_bxy = crop_transfer(first["package"], 1, 4)
            cli_bxy = _crop_cli(first["package"], 1, 4)
            if cli_bxy != transfer_bxy:
                raise RuntimeError("CLI crop output differs from protocol crop")
            bad_cli = subprocess.run(
                [sys.executable, "-B", "-m", "app.listening.runtime", "excerpt-crop",
                 "--start", "9", "--end", "10"],
                cwd=REPO_ROOT, input=json.dumps(first["package"]),
                capture_output=True, text=True, check=False,
            )
            if bad_cli.returncode == 0:
                raise RuntimeError("invalid crop window must exit non-zero")

            # 答复丢失的首签：行已落账，闭听仍须认列。
            controls.drop_once("/excerpt-issue", "joint-lost")
            try:
                request(port, "/excerpt-issue", request_id="joint-lost",
                        session_id=session_id, start=0, end=1)
            except (RemoteDisconnected, ConnectionError, OSError):
                pass
            else:
                raise RuntimeError("lost excerpt reply was expected to disconnect")

            closed = request(port, "/close", session_id=session_id)
            with transaction(station_dir / "public.sqlite3", write=False) as db:
                rows = db.execute(
                    "SELECT request_id, excerpt_id FROM excerpt_issues "
                    "WHERE session_id = ? ORDER BY rowid", (session_id,),
                ).fetchall()
            lost_id = next(row["excerpt_id"] for row in rows
                           if row["request_id"] == "joint-lost")
            expected_excerpts = [
                {"excerpt_id": first["excerpt_id"], "start": 0, "end": 6},
                {"excerpt_id": second["excerpt_id"], "start": 0, "end": 6},
                {"excerpt_id": lost_id, "start": 0, "end": 1},
            ]
            if closed["handover"].get("excerpts") != expected_excerpts:
                raise RuntimeError(f"handover excerpts mismatch: {closed['handover'].get('excerpts')}")
            archived = request(port, "/lookup", kind="open",
                                request_id=fixture["open_request_id"])
            if archived["handover"] != closed["handover"]:
                raise RuntimeError("lookup must return the same closed handover")

            # 闭听/重开后凭原号同参复领原包；闭听后新签 409。
            if request(port, "/excerpt-issue", request_id="joint-one",
                      session_id=session_id, start=0, end=6) != first:
                raise RuntimeError("original package must replay after close")
            replay_lost = request(port, "/excerpt-issue", request_id="joint-lost",
                                  session_id=session_id, start=0, end=1)
            if replay_lost["excerpt_id"] != lost_id:
                raise RuntimeError("lost request replay changed excerpt id")
            request(port, "/excerpt-issue", 409, request_id="joint-after-close",
                   session_id=session_id, start=0, end=1)
            reopened = request(port, "/open", request_id=fixture["open_request_id"],
                               revision_id=receipt["revision_id"])["receipt"]
            if reopened != receipt:
                raise RuntimeError("same open request must recover the original receipt")

            # 闭听先成立、首签尚在提交闸门：该首签 409 且不入清单。
            race_open = request(port, "/open", request_id="joint-race-listen",
                                revision_id=receipt["revision_id"])["receipt"]
            race_sid = race_open["session_id"]
            reached, release = controls.pause_once("before_excerpt_commit", "joint-race")
            pool = ThreadPoolExecutor(max_workers=2)
            future = pool.submit(
                post_json, port, "/excerpt-issue",
                {"request_id": "joint-race", "session_id": race_sid, "start": 0, "end": 2},
            )
            if not reached.wait(5):
                raise RuntimeError("race issue never reached commit checkpoint")
            race_closed = request(port, "/close", session_id=race_sid)
            release.set()
            race_status, race_data = future.result(timeout=5)
            pool.shutdown()
            if (race_status, race_data) != (409, {"error": "session_closed"}):
                raise RuntimeError(f"close-first race must be 409, got {race_status} {race_data}")
            if "excerpts" in race_closed["handover"]:
                raise RuntimeError("racing unsigned excerpt must not be listed")
            request(port, "/excerpt-issue", 409, request_id="joint-race-after",
                   session_id=race_sid, start=0, end=1)
            race_archived = request(port, "/lookup", kind="open", request_id="joint-race-listen")
            if race_archived["handover"] != race_closed["handover"]:
                raise RuntimeError("race session closed document must read back")

        # 发行服务已停；删除暂存库目录，模拟原包之外的两份业务库与发行台均不可读。
        shutil.rmtree(station_dir)
        verifier_bytes = verifier_config.read_bytes()
        checks = []
        with isolated_checker(running_verifier, verifier_bytes, station_dir) as vport:
            def check(excerpt_id, start, end, transfer, expected=200):
                return request(vport, "/excerpt-check", expected,
                               excerpt_id=excerpt_id, start=start, end=end, transfer=transfer)

            got = check(first["excerpt_id"], 1, 2, transfer_b1)
            if base64.b64decode(got["audio_b64"]) != b"B" or got["provenance"] != [
                {"source_id": sources["A"], "start": 1, "end": 2}
            ]:
                raise RuntimeError(f"[1,2) check mismatch: {got}")
            checks.append({"window": [1, 2], "ascii": "B",
                           "provenance": got["provenance"]})

            got = check(first["excerpt_id"], 4, 5, transfer_b4)
            if base64.b64decode(got["audio_b64"]) != b"B" or got["provenance"] != [
                {"source_id": sources["A"], "start": 1, "end": 2}
            ]:
                raise RuntimeError(f"[4,5) check mismatch: {got}")
            checks.append({"window": [4, 5], "ascii": "B",
                           "provenance": got["provenance"]})

            got = check(first["excerpt_id"], 1, 4, transfer_bxy)
            expected_prov = [
                {"source_id": sources["A"], "start": 1, "end": 2},
                {"source_id": sources["B"], "start": 0, "end": 2},
            ]
            if (base64.b64decode(got["audio_b64"]) != b"Bxy"
                    or got["provenance"] != expected_prov
                    or (got["revision_id"], got["excerpt_id"], got["start"], got["end"])
                    != (receipt["revision_id"], first["excerpt_id"], 1, 4)):
                raise RuntimeError(f"[1,4) check mismatch: {got}")
            if check(first["excerpt_id"], 1, 4, cli_bxy) != got:
                raise RuntimeError("CLI transfer must verify to the same result")
            checks.append({"window": [1, 4], "ascii": "Bxy", "provenance": got["provenance"]})

            # 借用另一试听位置 / 另一摘样的核据 -> 422 且无字节。
            for bad_call in (
                (first["excerpt_id"], 4, 5, transfer_b1),
                (second["excerpt_id"], 1, 2, transfer_b1),
            ):
                rejected = check(*bad_call, 422)
                if rejected != {"error": "excerpt_verification_failed"} or "audio_b64" in rejected:
                    raise RuntimeError(f"borrowed evidence must be 422 without audio: {rejected}")

            # 改动字节或出处 -> 422。
            tampered_bytes = json.loads(json.dumps(transfer_bxy))
            tampered_bytes["audio_b64"] = base64.b64encode(b"BxX").decode()
            check(first["excerpt_id"], 1, 4, tampered_bytes, 422)
            tampered_prov = json.loads(json.dumps(transfer_bxy))
            tampered_prov["provenance"][1]["end"] = 1
            check(first["excerpt_id"], 1, 4, tampered_prov, 422)
            tampered_evidence = json.loads(json.dumps(transfer_b1))
            tampered_evidence["evidence"]["envelope"]["sig"] = "0" * 64
            check(first["excerpt_id"], 1, 2, tampered_evidence, 422)

            # 空窗 / 越出原签区间 / 格式无效 -> 400。
            check(first["excerpt_id"], 1, 1, transfer_bxy, 400)
            check(first["excerpt_id"], 0, 7, transfer_bxy, 400)
            check(first["excerpt_id"], 6, 7, transfer_bxy, 400)

    summary = {
        "case_id": "excerpt-joint-v1",
        "sample": "ABxyBCD: B@1 and B@4 both map to A[1,2)",
        "checked": checks,
        "distinct_excerpt_ids": first["excerpt_id"] != second["excerpt_id"],
        "handover_excerpts": expected_excerpts,
        "lost_reply_listed": True,
        "replay_after_close": True,
        "close_first_race_409": True,
        "offline_verifier_without_databases": True,
        "attacks_rejected_422": ["position-borrow", "sheet-borrow", "byte-change",
                                 "provenance-change", "evidence-sig-change"],
        "format_range_400": True,
    }
    print("POINTWISE_EXCERPT_JOINT " + json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return summary


if __name__ == "__main__":
    check_v1()
    check_joint()
    print("EXCERPT_FIXTURE_ALL_OK")
