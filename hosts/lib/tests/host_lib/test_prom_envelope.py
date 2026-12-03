import pytest

from flux_job_parse import parse_prom_result
from prom_envelope import prom_result

# DECIDED: the two envelope parsers stay two copies, held equal by
# `test_the_two_envelope_parsers_agree` (operator ruling on #10374, 2026-12-03).
# `prom_envelope.py` ships in host packages and `flux_job_parse.py` in Flux Job ConfigMaps, and
# a marker in either file would change a shipped payload, so the ruling is recorded here.
ENVELOPES = {
    "success": {"status": "success", "data": {"result": [{"metric": {}}]}},
    "missing data": {"status": "success"},
    "null data": {"status": "success", "data": None},
    "null result": {"status": "success", "data": {"result": None}},
    "non-list result": {"status": "success", "data": {"result": {"metric": {}}}},
    "non-object series": {"status": "success", "data": {"result": [{}, "up"]}},
    "failed status": {"status": "error", "error": "parse error at char 3"},
    "non-object body": ["status", "success"],
}


def _outcome(parse, body: object) -> tuple[str, object]:
    try:
        return "result", parse(body)
    except ValueError as err:
        return "error", str(err)


def test_an_absent_data_or_result_reads_as_no_series():
    assert prom_result({"status": "success"}) == []
    assert prom_result({"status": "success", "data": {}}) == []


@pytest.mark.parametrize("body", ENVELOPES.values(), ids=ENVELOPES.keys())
def test_the_two_envelope_parsers_agree(body):
    assert _outcome(prom_result, body) == _outcome(parse_prom_result, body)
