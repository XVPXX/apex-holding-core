"""Testes do geo_matcher — distância HQ Muriaé/MG e badge logístico."""

from __future__ import annotations

import unittest

from src.modules.bidding.geo_matcher import (
    HQ_CITY,
    HQ_LAT,
    HQ_LON,
    LOGISTICS_BADGE_LABEL,
    PRIORITY_RADIUS_KM,
    assess_logistics,
    fold_city,
    haversine_km,
    infer_municipality_from_agency,
    logistics_fields_for_notice,
    lookup_city_coords,
    resolve_municipality,
)


class GeoMatcherTests(unittest.TestCase):
    def test_haversine_same_point_is_zero(self) -> None:
        self.assertAlmostEqual(
            haversine_km(HQ_LAT, HQ_LON, HQ_LAT, HQ_LON),
            0.0,
            places=5,
        )

    def test_haversine_muriae_to_vicosa_is_reasonable(self) -> None:
        coords = lookup_city_coords("Viçosa", "MG")
        assert coords is not None
        distance = haversine_km(HQ_LAT, HQ_LON, coords[0], coords[1])
        self.assertGreater(distance, 40)
        self.assertLess(distance, 120)

    def test_fold_city_strips_accents(self) -> None:
        self.assertEqual(fold_city("Muriaé"), "muriae")
        self.assertEqual(fold_city("Juiz de Fora"), "juiz de fora")

    def test_hq_muriae_gets_badge(self) -> None:
        result = assess_logistics(municipality="Muriaé", uf="MG")
        self.assertTrue(result.known_city)
        self.assertTrue(result.low_logistics_cost)
        self.assertEqual(result.badge_label, LOGISTICS_BADGE_LABEL)
        self.assertIsNotNone(result.distance_km)
        assert result.distance_km is not None
        self.assertLessEqual(result.distance_km, 1.0)
        self.assertEqual(result.municipality, HQ_CITY)

    def test_itaperuna_within_priority_radius(self) -> None:
        result = assess_logistics(municipality="Itaperuna", uf="RJ")
        self.assertTrue(result.known_city)
        assert result.distance_km is not None
        self.assertLessEqual(result.distance_km, PRIORITY_RADIUS_KM)
        self.assertTrue(result.low_logistics_cost)
        self.assertEqual(result.badge_label, LOGISTICS_BADGE_LABEL)

    def test_campos_may_be_outside_or_borderline(self) -> None:
        result = assess_logistics(municipality="Campos dos Goytacazes", uf="RJ")
        self.assertTrue(result.known_city)
        assert result.distance_km is not None
        # Dataset deve calcular; badge só se ≤ 150 km
        if result.distance_km <= PRIORITY_RADIUS_KM:
            self.assertTrue(result.low_logistics_cost)
        else:
            self.assertFalse(result.low_logistics_cost)
            self.assertEqual(result.badge_label, "")

    def test_unknown_city_graceful_fallback(self) -> None:
        result = assess_logistics(municipality="Cidade Inexistente XYZ", uf="AM")
        self.assertFalse(result.known_city)
        self.assertIsNone(result.distance_km)
        self.assertFalse(result.low_logistics_cost)
        self.assertEqual(result.badge_label, "")

    def test_infer_municipality_from_prefeitura(self) -> None:
        city = infer_municipality_from_agency("Prefeitura Municipal de Ubá")
        self.assertIn("Ub", city)

    def test_resolve_from_agency_when_municipality_empty(self) -> None:
        city = resolve_municipality(
            municipality="",
            agency_name="Prefeitura Municipal de Cataguases",
            uf="MG",
        )
        self.assertTrue(city)
        result = assess_logistics(
            municipality="",
            agency_name="Prefeitura Municipal de Cataguases",
            uf="MG",
        )
        self.assertTrue(result.low_logistics_cost)

    def test_logistics_fields_for_notice_shape(self) -> None:
        fields = logistics_fields_for_notice(
            municipality="Muriaé",
            agency_name="",
            uf="MG",
        )
        self.assertEqual(fields["logistics_badge"], LOGISTICS_BADGE_LABEL)
        self.assertTrue(fields["low_logistics_cost"])
        self.assertEqual(fields["municipality"], "Muriaé")

    def test_uf_mismatch_rejects_lookup(self) -> None:
        # Muriaé está cadastrada como MG; UF=SP deve falhar no lookup estrito
        self.assertIsNone(lookup_city_coords("Muriaé", "SP"))

    def test_juiz_de_fora_distance_computed(self) -> None:
        result = assess_logistics(municipality="Juiz de Fora", uf="MG")
        self.assertTrue(result.known_city)
        assert result.distance_km is not None
        self.assertGreater(result.distance_km, 50)


if __name__ == "__main__":
    unittest.main()
