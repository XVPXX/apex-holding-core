"""Testes do dataset e autocomplete de municípios de MG."""

from __future__ import annotations

import unittest

from src.modules.bidding.mg_municipalities import (
    MG_MUNICIPALITY_COUNT,
    filter_mg_municipalities,
    load_mg_municipalities,
    mg_municipality_names,
    municipalities_for_uf,
)


class MgMunicipalitiesTests(unittest.TestCase):
    def test_dataset_has_at_least_853(self) -> None:
        rows = load_mg_municipalities()
        self.assertGreaterEqual(len(rows), MG_MUNICIPALITY_COUNT)
        self.assertGreaterEqual(len(mg_municipality_names()), 853)

    def test_includes_key_cities(self) -> None:
        names = set(mg_municipality_names())
        for city in (
            "Muriaé",
            "Belo Horizonte",
            "Juiz de Fora",
            "Uberlândia",
            "Uberaba",
            "Contagem",
        ):
            self.assertIn(city, names)

    def test_filter_by_query(self) -> None:
        hits = filter_mg_municipalities("muria")
        self.assertIn("Muriaé", hits)
        self.assertGreaterEqual(len(hits), 1)

    def test_municipalities_for_uf_mg(self) -> None:
        payload = municipalities_for_uf("MG", query="belo", limit=10)
        self.assertEqual(payload["uf"], "MG")
        self.assertEqual(payload["source"], "mg_dataset")
        self.assertGreaterEqual(payload["count"], 853)
        self.assertTrue(
            any("Belo Horizonte" == name for name in payload["names"])
        )

    def test_municipalities_for_other_uf_uses_chunk(self) -> None:
        payload = municipalities_for_uf(
            "SP",
            fallback=["Campinas", "Santos", "Ribeirão Preto"],
            query="cam",
        )
        self.assertEqual(payload["uf"], "SP")
        self.assertIn("ibge_chunk", payload["source"])
        self.assertGreaterEqual(int(payload.get("chunk_count") or 0), 640)
        self.assertTrue(payload["free_text"])
        self.assertIn("Campinas", payload["names"])

    def test_sp_rj_full_lists(self) -> None:
        sp = municipalities_for_uf("SP")
        rj = municipalities_for_uf("RJ")
        self.assertGreaterEqual(sp["count"], 640)
        self.assertGreaterEqual(rj["count"], 90)
        self.assertIn("São Paulo", sp["names"])
        self.assertIn("Rio de Janeiro", rj["names"])


if __name__ == "__main__":
    unittest.main()
