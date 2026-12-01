import base64
import json
from contextlib import contextmanager
from http.client import RemoteDisconnected
from pathlib import Path
from tempfile import TemporaryDirectory

from app.listening.runtime import post_json, running_service
from tests.support import Controls


FIXTURE = Path(__file__).resolve().parent / "examples" / "excerpt_day.json"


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


if __name__ == "__main__":
    check_v1()
