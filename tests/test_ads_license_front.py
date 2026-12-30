from client.ads_license_front import parse_front_lines


def test_front_reads_ln_fn_and_us_address_without_other_fields():
    lines = [
        "California USA",
        "DRIVER LICENSE",
        "DL Z9999900",
        "EXP 12/31/2040",
        "LN SAMPLE-PERSON",
        "FN TAYLOR J.",
        "840 EXAMPLE WAY",
        "ANYTOWN, CA 91234",
        "DOB 01/01/1901",
        "SSN 000-00-0000",
    ]
    assert parse_front_lines(lines) == {
        "full_name": "TAYLOR J. SAMPLE-PERSON",
        "street": "840 EXAMPLE WAY",
        "city": "ANYTOWN",
        "state": "CA",
        "zip": "91234",
        "dob": "1901-01-01",
    }


def test_front_reads_numbered_fields_and_keeps_apartment_and_zip_extension():
    lines = [
        "Florida",
        "DRIVER LICENSE",
        "1 O’EXAMPLE",
        "2 GENEVIEVE RAE, JR",
        "8 12-34 TEST LANE",
        "APT 2-B",
        "MOCK TOWN FL 31313-0123",
        "3 DOB 03/03/1903",
    ]
    assert parse_front_lines(lines) == {
        "full_name": "GENEVIEVE RAE O’EXAMPLE JR",
        "street": "12-34 TEST LANE APT 2-B",
        "city": "MOCK TOWN",
        "state": "FL",
        "zip": "31313-0123",
        "dob": "1903-03-03",
    }


def test_front_reads_explicit_split_names_and_address_on_a_single_line():
    assert parse_front_lines(
        [
            "LAST NAME:",
            "DÉMO",
            "FIRST NAME: ALEX",
            "MIDDLE NAME: D.",
            "NAME SUFFIX: III",
            "Address:8 AVENUE A, UNIT C, STATE COLLEGE, pa 16801",
        ]
    ) == {
        "full_name": "ALEX D. DÉMO III",
        "street": "8 AVENUE A, UNIT C",
        "city": "STATE COLLEGE",
        "state": "PA",
        "zip": "16801",
    }


def test_front_reads_aamva_concatenated_name_label():
    assert parse_front_lines(["Name: Sample, Alex J., Sr."]) == {"full_name": "Alex J. Sample Sr."}


def test_front_leaves_ambiguous_name_blank_and_reads_address():
    assert parse_front_lines(
        [
            "LN MOCK",
            "LN SAMPLE",
            "FN ALEX",
            "SAMPLE ALEX",
            "123 EXAMPLE ST",
            "FIXTURE, MA 01001",
        ]
    ) == {"street": "123 EXAMPLE ST", "city": "FIXTURE", "state": "MA", "zip": "01001"}


def test_front_leaves_ambiguous_address_and_unlabeled_name_blank():
    assert (
        parse_front_lines(
            [
                "DRIVER LICENSE",
                "ALEX MOCK",
                "17 EXAMPLE RD",
                "PLACE, OR 97000",
                "25 DEMO ST",
                "TOWN, NV 89000",
            ]
        )
        == {}
    )


def test_front_does_not_treat_license_numbers_or_non_us_postal_codes_as_addresses():
    assert parse_front_lines(
        [
            "DL 123456789",
            "DOB 1990/01/01",
            "ISS 01/01/2025",
            "1 DOB",
            "2 EXP",
            "123 EXAMPLE ROAD",
            "FIXTURE, ON A1B 2C3",
            "DD ZZ 12345",
        ]
    ) == {"dob": "1990-01-01"}


def test_front_does_not_use_the_numbered_given_name_when_street_is_missing():
    assert parse_front_lines(["1 EXAMPLE", "2 ALEX Q.", "TEST CITY, MA 01234"]) == {
        "full_name": "ALEX Q. EXAMPLE",
        "city": "TEST CITY",
        "state": "MA",
        "zip": "01234",
    }


def test_front_reads_a_numbered_name_joined_to_its_field_number():
    assert parse_front_lines(["1 EXAMPLE", "2ALEX Q.", "12 SAMPLE RD", "TEST CITY, WA 98000"]) == {
        "full_name": "ALEX Q. EXAMPLE",
        "street": "12 SAMPLE RD",
        "city": "TEST CITY",
        "state": "WA",
        "zip": "98000",
    }


def test_front_reads_birth_date_with_other_date_fields_on_same_line():
    assert parse_front_lines(["3DOB04/09/1980 4A ISS 01/01/2023", "4B EXP 02/02/2031"]) == {
        "dob": "1980-04-09",
    }


def test_front_reads_split_birth_date_and_normalizes_duplicate_formats():
    assert parse_front_lines(["DATE OF BIRTH:", "2 - 29 - 1984", "D.O.B. 1984-02-29"]) == {
        "dob": "1984-02-29",
    }


def test_front_leaves_unlabeled_invalid_or_conflicting_birth_dates_blank():
    assert parse_front_lines(["3 02/29/1980", "ISS 01/01/2023", "EXP 02/02/2031"]) == {}
    assert parse_front_lines(["DOB 02/29/1981", "DOB 01/01/9999", "DOB 01/02-1970"]) == {}
    assert parse_front_lines(["DOB 10/31/1980", "DOB 11/30/1980"]) == {}
    assert parse_front_lines(["DOB 01/02/1980 01/03/1980"]) == {}
