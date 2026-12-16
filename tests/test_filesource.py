import json

import pytest

from app import filesource


def test_csv_alias_headers_map_to_canonical_fields():
    content = ("Hospital Number,Given,Surname,Date of Birth,Gender,Telephone,Email Address\n"
               "MRN-900,Ada,Lovelace,1815-12-10,F,+353 85 111 2222,ada@example.com\n").encode()
    rows, fmt = filesource.parse_upload("people.csv", content)
    assert fmt == "csv"
    assert "patients" in rows
    row = rows["patients"][0]
    assert row["mrn"] == "MRN-900"
    assert row["first_name"] == "Ada"
    assert row["last_name"] == "Lovelace"
    assert row["dob"] == "1815-12-10"
    assert row["sex"] == "F"
    assert row["phone"] == "+353 85 111 2222"
    assert row["email"] == "ada@example.com"


def test_csv_entity_inference_and_rejection():
    lab_csv = b"patient,test,analyte result,unit\nMRN-1,Bob,Hemoglobin,g/dL\n"
    entity, rows = filesource.parse_csv(lab_csv)
    assert entity == "lab_results"
    with pytest.raises(ValueError):
        filesource.parse_csv(b"foo,bar,baz\n1,2,3\n")


def test_csv_semicolon_delimiter_sniffed():
    content = "mrn;first_name;last_name\nMRN-1;Ann;Lee\n".encode()
    entity, rows = filesource.parse_csv(content)
    assert entity == "patients"
    assert rows[0]["mrn"] == "MRN-1"
    assert rows[0]["last_name"] == "Lee"


def test_json_list_with_entity_field():
    content = json.dumps([
        {"entity": "patient", "mrn": "MRN-J1", "first_name": "Jo", "last_name": "Son"},
        {"record_type": "appointment", "patient": "MRN-J1", "scheduled_at": "2026-02-01T10:00"},
    ]).encode()
    rows, fmt = filesource.parse_json(content)
    assert fmt == "json"
    assert rows["patients"][0]["mrn"] == "MRN-J1"
    assert rows["appointments"][0]["scheduled_at"] == "2026-02-01T10:00"


def test_json_object_grouped_keys():
    content = json.dumps({"patients": [{"mrn": "MRN-J2"}],
                          "lab_results": [{"test_name": "CRP", "value": 12}]}).encode()
    rows, fmt = filesource.parse_json(content)
    assert fmt == "json"
    assert rows["patients"][0]["mrn"] == "MRN-J2"
    assert rows["lab_results"][0]["value"] == 12


def test_json_unrecognisable_raises():
    with pytest.raises(ValueError):
        filesource.parse_json(json.dumps({"whatever": [1, 2]}).encode())


def test_jsonl_mixed_records():
    lines = [
        json.dumps({"entity": "patient", "mrn": "MRN-L1", "first_name": "Li"}),
        json.dumps({"mrn": "MRN-L2", "first_name": "Inferred"}),
        "",
    ]
    rows, fmt = filesource.parse_jsonl("\n".join(lines).encode())
    assert fmt == "json"
    assert len(rows["patients"]) == 2


def test_fhir_bundle_patient_and_observation():
    bundle = {"resourceType": "Bundle", "entry": [
        {"resource": {
            "resourceType": "Patient", "id": "p1",
            "identifier": [{"value": "MRN-F1", "type": {"text": "MRN"}}],
            "name": [{"use": "official", "given": ["Fio"], "family": "Firth"}],
            "birthDate": "1990-04-04", "gender": "female",
            "telecom": [{"system": "email", "value": "fio@example.com"}]}},
        {"resource": {
            "resourceType": "Observation", "id": "o1",
            "subject": {"reference": "Patient/p1"},
            "code": {"text": "Hemoglobin", "coding": [{"code": "718-7", "display": "Hemoglobin"}]},
            "valueQuantity": {"value": 8.1, "unit": "g/dL"},
            "referenceRange": [{"low": {"value": 13.0}, "high": {"value": 17.0}}],
            "effectiveDateTime": "2026-01-02T08:00:00Z", "status": "final"}},
    ]}
    rows, fmt = filesource.parse_upload("bundle.json", json.dumps(bundle).encode())
    assert fmt == "fhir"
    pat = rows["patients"][0]
    assert pat["mrn"] == "MRN-F1"
    assert pat["first_name"] == "Fio"
    assert pat["last_name"] == "Firth"
    obs = rows["lab_results"][0]
    assert obs["patient"] == "p1"
    assert obs["test_name"] == "Hemoglobin"
    assert obs["value"] == 8.1
    assert obs["unit"] == "g/dL"
    assert obs["ref_low"] == 13.0
    assert obs["ref_high"] == 17.0


def test_parse_upload_empty_raises():
    with pytest.raises(ValueError):
        filesource.parse_upload("x.csv", b"")