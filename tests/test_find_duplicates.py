#!/usr/bin/env python3
"""Unit and integration tests for find_duplicates.py."""

from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

import find_duplicates as fd

WORKSPACE_CSV = Path(__file__).resolve().parent.parent / "contacts.csv"


def _make_contact(
    idx: int,
    rec_id: str,
    name: str = "",
    email: str = "",
    phone: str = "",
    city: str = "",
    default_cc: str | None = "34",
) -> fd.Contact:
    return fd.Contact(
        index=idx,
        record_id=rec_id,
        raw_name=name,
        raw_email=email,
        raw_phone=phone,
        raw_city=city,
        extra={},
        name=fd.parse_name(name),
        email=fd.parse_email(email),
        phone=fd.parse_phone(phone, default_country_code=default_cc),
        city_normalized=fd.normalize_text(city),
    )


class TestSampleContactsCSV(unittest.TestCase):
    def test_contacts_csv_end_to_end(self) -> None:
        contacts, cc = fd.load_contacts_csv(WORKSPACE_CSV)
        self.assertEqual(len(contacts), 20)
        self.assertEqual(cc, "34")

        report = fd.analyze_contacts(contacts, detected_country_code=cc)

        # 4 definite duplicate groups
        group_id_sets = [
            {contacts[i].record_id for i in g.member_indices}
            for g in report.definite_groups
        ]
        self.assertEqual(
            group_id_sets,
            [
                {"1", "6", "13"},
                {"3", "8", "14"},
                {"4", "11", "16"},
                {"12", "20"},
            ],
        )

        # Transitive closure detected specifically on Javier Ruiz cluster (3 <-> 8 <-> 14)
        self.assertFalse(report.definite_groups[0].has_transitive_links)
        self.assertTrue(report.definite_groups[1].has_transitive_links)

        # Suggested golden record names preserve full un-inverted accented forms
        self.assertEqual(report.definite_groups[0].suggested_record["name"], "María García López")
        self.assertEqual(report.definite_groups[1].suggested_record["name"], "Javier Ruiz Moreno")
        self.assertEqual(report.definite_groups[2].suggested_record["name"], "Lucía Fernández")
        self.assertEqual(report.definite_groups[3].suggested_record["name"], "Sergio Molina")

        # 3 possible duplicates for human review (clustered at entity level, so ID 10 appears once)
        review_pairs = [
            (
                frozenset(contacts[i].record_id for i in r.left_indices),
                frozenset(contacts[i].record_id for i in r.right_indices),
            )
            for r in report.possible_reviews
        ]
        self.assertEqual(len(review_pairs), 3)
        self.assertIn((frozenset({"2"}), frozenset({"17"})), review_pairs)
        self.assertIn((frozenset({"1", "6", "13"}), frozenset({"10"})), review_pairs)
        self.assertIn((frozenset({"7"}), frozenset({"18"})), review_pairs)

        # Shared Madrid landline (IDs 5 & 9) is NOT merged, flagged as shared-contact warning
        self.assertEqual(len(report.shared_contact_warnings), 1)
        w = report.shared_contact_warnings[0]
        self.assertEqual({contacts[w.idx_a].record_id, contacts[w.idx_b].record_id}, {"5", "9"})

        # Unflagged unique records: Laura Gómez (15) and Raúl Domínguez (19)
        self.assertEqual({contacts[i].record_id for i in report.unique_indices}, {"15", "19"})


class TestNormalization(unittest.TestCase):
    def test_phone_normalization_spain_and_intl(self) -> None:
        self.assertEqual(fd.parse_phone("+34 612 345 678", "34").normalized, "+34612345678")
        self.assertEqual(fd.parse_phone("0034 612 34 56 78", "34").normalized, "+34612345678")
        self.assertEqual(fd.parse_phone("612345678", "34").normalized, "+34612345678")
        self.assertEqual(fd.parse_phone("34612345678", "34").normalized, "+34612345678")
        self.assertFalse(fd.parse_phone("+34 612 345 678", "34").is_landline)
        self.assertTrue(fd.parse_phone("+34 91 555 12 34", "34").is_landline)

        # UK trunk-zero handling
        self.assertEqual(fd.parse_phone("+44 (0) 7911 123456", "44").normalized, "+447911123456")
        self.assertEqual(fd.parse_phone("07911 123456", "44").normalized, "+447911123456")
        self.assertTrue(fd.parse_phone("020 7946 0958", "44").is_landline)

        # US formats
        self.assertEqual(fd.parse_phone("+1 (555) 123-4567", "1").normalized, "+15551234567")
        self.assertEqual(fd.parse_phone("555.123.4567", "1").normalized, "+15551234567")
        self.assertEqual(fd.parse_phone("1-555-123-4567", "1").normalized, "+15551234567")

    def test_phone_extensions_distinguished(self) -> None:
        p1 = fd.parse_phone("+34 91 555 12 34 ext. 101", "34")
        p2 = fd.parse_phone("+34 91 555 12 34 x202", "34")
        p3 = fd.parse_phone("+34 91 555 12 34 ext 101", "34")
        self.assertEqual(fd.compare_phones(p1, p2), "DIFFERENT")
        self.assertEqual(fd.compare_phones(p1, p3), "EXACT_LANDLINE")

    def test_email_normalization_and_aliases(self) -> None:
        e1 = fd.parse_email("  MARIA.GARCIA@GMAIL.COM ")
        e2 = fd.parse_email("mariagarcia+crm@googlemail.com")
        self.assertEqual(e1.normalized, "maria.garcia@gmail.com")
        self.assertEqual(fd.compare_emails(e1, e2), "CANONICAL")

        # Typo detection (domain typo & long non-digit local typo, but NOT numbered accounts)
        e3 = fd.parse_email("maria.garcia@gmial.com")
        self.assertEqual(fd.compare_emails(e1, e3), "TYPO")
        self.assertEqual(
            fd.compare_emails(fd.parse_email("maria.garcia@gmail.com"), fd.parse_email("maria.garica@gmail.com")),
            "TYPO",
        )
        self.assertEqual(
            fd.compare_emails(fd.parse_email("user1@example.com"), fd.parse_email("user2@example.com")),
            "DIFFERENT",
        )

        # Role email detection
        role = fd.parse_email("sales@acme.com")
        self.assertTrue(role.is_role)
        self.assertEqual(fd.compare_emails(role, fd.parse_email("SALES@acme.com")), "ROLE")

    def test_name_parsing_and_matching(self) -> None:
        # Comma inversion + accents + extra surname
        self.assertEqual(
            fd.compare_names(fd.parse_name("María García"), fd.parse_name("García López, María")),
            "STRONG_VARIANT",
        )
        # Honorifics & suffixes
        self.assertEqual(
            fd.compare_names(fd.parse_name("Dr. Robert Smith Jr."), fd.parse_name("Bob Smith")),
            "NICKNAME_OR_FUZZY",
        )
        # Spanish nicknames
        self.assertEqual(
            fd.compare_names(fd.parse_name("José Martínez"), fd.parse_name("Pepe Martinez")),
            "NICKNAME_OR_FUZZY",
        )
        # Typo in surname
        self.assertEqual(
            fd.compare_names(fd.parse_name("María García"), fd.parse_name("Maria Garica")),
            "NICKNAME_OR_FUZZY",
        )
        # Reordered tokens without comma
        self.assertEqual(
            fd.compare_names(fd.parse_name("García María"), fd.parse_name("María García")),
            "STRONG_VARIANT",
        )
        # Gendered first names must NOT fuzzy-match
        self.assertEqual(
            fd.compare_names(fd.parse_name("María García"), fd.parse_name("Mario García")),
            "SURNAME_ONLY_CONFLICT",
        )
        self.assertEqual(
            fd.compare_names(fd.parse_name("Luis Pérez"), fd.parse_name("Luisa Pérez")),
            "SURNAME_ONLY_CONFLICT",
        )
        # Conflicting second surnames must NOT match as strong variant
        self.assertEqual(
            fd.compare_names(fd.parse_name("Pedro Sánchez López"), fd.parse_name("Pedro Sánchez Ruiz")),
            "FIRST_ONLY_CONFLICT",
        )


class TestEdgeCasesAndClustering(unittest.TestCase):
    def test_role_email_does_not_merge_different_people(self) -> None:
        contacts = [
            _make_contact(0, "1", "Carlos Vega", "info@acme.es", "+34 611 111 111", "Madrid"),
            _make_contact(1, "2", "Sofía Ramos", "info@acme.es", "+34 622 222 222", "Madrid"),
        ]
        report = fd.analyze_contacts(contacts)
        self.assertEqual(len(report.definite_groups), 0)
        self.assertEqual(len(report.shared_contact_warnings), 1)

    def test_conflict_aware_transitive_bridge_blocked(self) -> None:
        # Blank bridge record connects Carlos (phone) and Elena (email),
        # but Carlos and Elena have conflicting first names -> must NOT merge into one cluster!
        contacts = [
            _make_contact(0, "1", "Carlos Pérez", "carlos@acme.es", "+34 611 111 111"),
            _make_contact(1, "2", "", "family@acme.es", "+34 611 111 111"),
            _make_contact(2, "3", "Elena Pérez", "family@acme.es", "+34 622 222 222"),
        ]
        report = fd.analyze_contacts(contacts)
        for group in report.definite_groups:
            ids = {contacts[i].record_id for i in group.member_indices}
            self.assertFalse({"1", "3"}.issubset(ids))
        self.assertGreaterEqual(len(report.shared_contact_warnings), 1)

    def test_surname_change_flagged_for_review_not_blindly_merged(self) -> None:
        contacts = [
            _make_contact(0, "1", "María García", "maria.g@gmail.com", "+34 612 345 678"),
            _make_contact(1, "2", "María López", "maria.l@gmail.com", "+34 612 345 678"),
        ]
        report = fd.analyze_contacts(contacts)
        self.assertEqual(len(report.definite_groups), 0)
        self.assertEqual(len(report.possible_reviews), 1)

    def test_blocking_scales_above_300_records(self) -> None:
        contacts = [
            _make_contact(i, str(i + 1), f"Person{i} Surname{i}", f"p{i}@example.com", f"+34 600 {i:06d}")
            for i in range(320)
        ]
        # Inject messy duplicates across blocking boundaries
        contacts.append(_make_contact(320, "321", "Surname10, Person10", "other@corp.com", "600000010"))
        contacts.append(_make_contact(321, "322", "P. Surname25", "p25@example.com", ""))
        contacts.append(_make_contact(322, "323", "Person40 Surname40", "p40@exmaple.com", ""))  # email typo

        report = fd.analyze_contacts(contacts)
        group_sets = [{contacts[i].record_id for i in g.member_indices} for g in report.definite_groups]
        self.assertIn({"11", "321"}, group_sets)
        self.assertIn({"26", "322"}, group_sets)
        self.assertIn({"41", "323"}, group_sets)

    def test_split_name_columns_no_city_and_exports(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            in_csv = tmp / "messy.csv"
            text_out = tmp / "result.txt"
            json_out = tmp / "report.json"
            csv_out = tmp / "report.csv"

            with in_csv.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["contact_id", "first_name", "last_name", "email_address", "phone_number"])
                writer.writerow(["A1", "José", "Gómez", "jose.gomez@gmail.com", "+34 611 222 333"])
                writer.writerow(["A2", "Pepe", "Gomez", "j.gomez+sales@gmail.com", "611-222-333"])
                writer.writerow(["A3", "Marta", "Vidal", "marta@vidal.es", "+34 699 888 777"])

            rc = fd.main([str(in_csv), "--output", str(text_out), "--json", str(json_out), "--csv", str(csv_out)])
            self.assertEqual(rc, 0)

            self.assertTrue(text_out.exists())
            text_content = text_out.read_text(encoding="utf-8")
            self.assertIn("DUPLICATE CONTACTS REPORT", text_content)
            self.assertIn("José Gómez", text_content)

            payload = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertEqual(payload["summary"]["definite_duplicate_groups"], 1)
            self.assertEqual(
                {m["id"] for m in payload["definite_duplicates"][0]["members"]},
                {"A1", "A2"},
            )

            with csv_out.open("r", encoding="utf-8", newline="") as fh:
                out_rows = list(csv.DictReader(fh))
            self.assertEqual(len(out_rows), 3)
            statuses = {r["id"]: r["status"] for r in out_rows}
            self.assertEqual(statuses, {"A1": "definite_duplicate", "A2": "definite_duplicate", "A3": "unique"})


if __name__ == "__main__":
    unittest.main()
