"""Robust error parsing, literal/condition injection guards, Page from registers, iterate order, retries."""

from urllib.parse import parse_qs

import pytest

from python_1c_odata import (
    AccumulationRegister,
    CalculationRegister,
    Catalog,
    DocumentJournal,
    F,
    Infobase,
    InformationRegister,
    ODataError,
    Page,
    Unauthorized,
    cast,
    startswith,
)
from python_1c_odata.errors import error_from_response
from python_1c_odata.literals import odata_datetime
from python_1c_odata.url import entity_key, slice_path, validate_condition

GUID = "41aa6331-954f-11e3-814b-005056c00008"
ROOT = "http://h/ib/odata/standard.odata"


# --- errors.py never crashes on odd bodies -------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "plain text",
        "[1, 2]",
        "123",
        "null",
        '"just a string"',
        '{"odata.error": "boom"}',
        '{"error": ["a"]}',
        '{"error": {"message": ["a"]}}',
        "",
    ],
)
def test_error_from_response_always_returns_odata_error(body):
    err = error_from_response(500, body)
    assert isinstance(err, ODataError)
    assert err.status == 500
    assert err.body == body


def test_error_string_payload_becomes_message():
    err = error_from_response(400, '{"odata.error": "bad filter"}')
    assert err.message == "bad filter"


async def test_plain_text_server_error_raises_odata_error(fake_odata, infobase):
    fake_odata.respond(500, "Internal Server Error", content_type="text/plain")
    with pytest.raises(ODataError) as exc:
        await Catalog(infobase, "Товары").query()
    assert "Internal Server Error" in str(exc.value)


async def test_json_list_error_raises_odata_error(fake_odata, infobase):
    fake_odata.respond(400, [{"x": 1}])
    with pytest.raises(ODataError):
        await Catalog(infobase, "Товары").query()


async def test_401_is_unauthorized(fake_odata, infobase):
    fake_odata.respond(401, "Unauthorized", content_type="text/plain")
    with pytest.raises(Unauthorized) as exc:
        await Catalog(infobase, "Товары").query()
    assert exc.value.status == 401
    assert isinstance(exc.value, ODataError)


# --- filter literal injection --------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "guid'x') or (1 eq 1",
        f"guid'{GUID}') or (1 eq 1 or Ref_Key eq guid'{GUID}'",
        "datetime'2024-01-01T00:00:00') or (1 eq 1",
        "datetime'x'",
    ],
)
def test_malformed_typed_literal_is_rejected(value):
    with pytest.raises(ValueError):
        str(F("Ref_Key") == value)


def test_valid_typed_literals_still_pass_through():
    assert str(F("Ref_Key") == f"guid'{GUID.upper()}'") == f"Ref_Key eq guid'{GUID}'"
    assert str(F("Date") >= "datetime'2024-03-20T00:00:00'") == (
        "Date ge datetime'2024-03-20T00:00:00'"
    )


def test_plain_string_quotes_are_doubled():
    expr = F("Description") == "x') or (1 eq 1"
    assert str(expr) == "Description eq 'x'') or (1 eq 1'"
    assert str(startswith(F("Description"), "O'Brien")) == "startswith(Description, 'O''Brien')"


@pytest.mark.parametrize("name", ["Цена) or (1 eq 1", "a b", "", "1abc", "x'", "a//b"])
def test_field_name_is_validated(name):
    with pytest.raises(ValueError):
        F(name)
    with pytest.raises(ValueError):
        startswith(name, "x")


def test_field_path_is_allowed():
    assert str(F("Контрагент/Description") == "x") == "Контрагент/Description eq 'x'"


def test_type_name_is_validated():
    assert str(cast(F("Сумма"), "'Edm.Decimal'")) == "cast(Сумма, 'Edm.Decimal')"
    with pytest.raises(ValueError):
        cast(F("Сумма"), "'Edm.String') or (1 eq 1'")


def test_nan_is_rejected():
    with pytest.raises(ValueError):
        str(F("Цена") > float("nan"))


def test_odata_datetime_rejects_injection():
    with pytest.raises(ValueError):
        odata_datetime("2024-01-01') or (1 eq 1")
    with pytest.raises(ValueError):
        odata_datetime("datetime'2024-01-01'),Condition='x'")
    assert odata_datetime("2024-03-20") == "datetime'2024-03-20'"


def test_entity_key_rejects_malformed_literals():
    with pytest.raises(ValueError):
        entity_key("R", {"Товар_Key": "guid'x'),Other=(guid'y'"})
    with pytest.raises(ValueError):
        entity_key("R", {"Тип": "'a'b'"})
    assert entity_key("R", {"Тип": "O'Brien"}) == "R(Тип='O''Brien')"


# --- register Condition --------------------------------------------------------------------


@pytest.mark.parametrize(
    "condition",
    [
        "Валюта_Key eq guid'aaa'')",
        "X eq 1),Period=datetime'2000-01-01T00:00:00'",
        "X eq 1,Period=datetime'2000-01-01T00:00:00'",
        "X eq 'unterminated",
        "(X eq 1",
        "X eq 1\n",
    ],
)
def test_condition_injection_is_rejected(condition):
    with pytest.raises(ValueError):
        validate_condition(condition)
    with pytest.raises(ValueError):
        slice_path(ROOT, "InformationRegister_Курсы", "SliceLast", condition=condition)


def test_condition_from_dsl_with_quotes_is_accepted():
    cond = (F("Валюта_Key") == f"guid'{GUID}'") & startswith(F("Description"), "O'Brien, Ltd")
    url = slice_path(ROOT, "InformationRegister_Курсы", "SliceLast", condition=str(cond))
    assert "startswith(Description, 'O''Brien, Ltd')" in url


def test_condition_escapes_url_delimiters():
    url = slice_path(
        ROOT, "InformationRegister_Курсы", "SliceLast", condition="Description eq 'a?b#c%d'"
    )
    assert "?" not in url and "#" not in url
    assert "'a%3Fb%23c%25d'" in url


async def test_condition_with_question_mark_reaches_server_intact(fake_odata, infobase):
    fake_odata.respond(200, {"value": []})
    await InformationRegister(infobase, "Курсы").slice_last(condition=F("Description") == "a?b&c")
    assert fake_odata.last["path"].endswith("SliceLast(Condition='Description eq 'a?b&c'')")
    assert fake_odata.last["query"] == "$format=json"


def test_calculation_dimensions_are_field_lists():
    with pytest.raises(ValueError):
        from python_1c_odata.url import calculation_virtual_path

        calculation_virtual_path(
            ROOT, "CalculationRegister_Н", "Base", main_register_dimensions="A'),X=('"
        )


# --- registers return Page -----------------------------------------------------------------


async def test_register_virtual_tables_return_page(fake_odata, infobase):
    fake_odata.respond(200, {"value": [{"n": 1}]})
    results = [
        await InformationRegister(infobase, "Курсы").slice_last(),
        await InformationRegister(infobase, "Курсы").slice_first(),
        await AccumulationRegister(infobase, "Остатки").balance(),
        await AccumulationRegister(infobase, "Остатки").turnovers(),
        await AccumulationRegister(infobase, "Остатки").balance_and_turnovers(),
        await CalculationRegister(infobase, "Начисления").schedule_data(),
        await CalculationRegister(infobase, "Начисления").base(),
    ]
    for page in results:
        assert isinstance(page, Page)
        assert page.value == [{"n": 1}]
        assert page["value"] == [{"n": 1}]


# --- iterate default $orderby -------------------------------------------------------------


async def test_iterate_orders_by_ref_key_by_default(fake_odata, infobase):
    fake_odata.respond(200, {"value": []})
    _ = [row async for row in Catalog(infobase, "Товары").iterate()]
    qs = parse_qs(fake_odata.last["query"])
    assert qs["$orderby"] == ["Ref_Key"]


async def test_iterate_keeps_explicit_orderby_and_allows_none(fake_odata, infobase):
    fake_odata.respond(200, {"value": []})
    _ = [row async for row in Catalog(infobase, "Товары").iterate(orderby="Code desc")]
    assert parse_qs(fake_odata.last["query"])["$orderby"] == ["Code desc"]
    _ = [row async for row in Catalog(infobase, "Товары").iterate(orderby="")]
    assert "$orderby" not in parse_qs(fake_odata.last["query"])


async def test_iterate_registers_and_journals_have_no_default_orderby(fake_odata, infobase):
    fake_odata.respond(200, {"value": []})
    for entity_set in (
        InformationRegister(infobase, "Курсы"),
        AccumulationRegister(infobase, "Остатки"),
        DocumentJournal(infobase, "Продажи"),
    ):
        _ = [row async for row in entity_set.iterate()]
        assert "$orderby" not in parse_qs(fake_odata.last["query"])


# --- retries -------------------------------------------------------------------------------


async def test_get_retries_on_503(fake_odata):
    fake_odata.respond_sequence(
        (503, "busy", "text/plain"),
        (502, "busy", "text/plain"),
        (200, {"value": [{"i": 1}]}),
    )
    async with Infobase(fake_odata.base_url, "ut", "u", "p", retries=2, retry_backoff=0) as ib:
        page = await Catalog(ib, "Товары").query()
    assert page.value == [{"i": 1}]
    assert len(fake_odata.requests) == 3


async def test_retries_give_up_with_last_error(fake_odata):
    fake_odata.respond(503, "busy", content_type="text/plain")
    async with Infobase(fake_odata.base_url, "ut", "u", "p", retries=1, retry_backoff=0) as ib:
        with pytest.raises(ODataError) as exc:
            await Catalog(ib, "Товары").query()
    assert exc.value.status == 503
    assert len(fake_odata.requests) == 2


async def test_post_is_not_retried(fake_odata):
    fake_odata.respond(503, "busy", content_type="text/plain")
    async with Infobase(fake_odata.base_url, "ut", "u", "p", retries=3, retry_backoff=0) as ib:
        with pytest.raises(ODataError):
            await Catalog(ib, "Товары").create({"Description": "X"})
    assert len(fake_odata.requests) == 1


async def test_no_retry_by_default(fake_odata, infobase):
    fake_odata.respond(503, "busy", content_type="text/plain")
    with pytest.raises(ODataError):
        await Catalog(infobase, "Товары").query()
    assert len(fake_odata.requests) == 1


async def test_retry_on_connection_error():
    async with Infobase("http://127.0.0.1:9", "ut", "u", "p", retries=1, retry_backoff=0) as ib:
        with pytest.raises(Exception) as exc:
            await Catalog(ib, "Товары").query()
    assert not isinstance(exc.value, ODataError)


def test_retries_must_be_non_negative():
    with pytest.raises(ValueError):
        Infobase("https://h", "ut", "u", "p", retries=-1)
