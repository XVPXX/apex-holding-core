"""Testes dos helpers de persistência/migração do Pipeline Kanban."""

from __future__ import annotations

import unittest

from src.modules.bidding.pipeline_kanban import (
    DEFAULT_PIPELINE_STAGE,
    PIPELINE_STAGES,
    PIPELINE_STORAGE_KEY,
    add_to_pipeline,
    migrate_pipeline_map,
    normalize_pipeline_stage,
    set_pipeline_stage,
)


class PipelineKanbanTests(unittest.TestCase):
    def test_canonical_stages_are_five(self) -> None:
        self.assertEqual(len(PIPELINE_STAGES), 5)
        self.assertEqual(
            PIPELINE_STAGES,
            (
                "oportunidades",
                "analise_edital",
                "em_cotacao",
                "proposta_enviada",
                "vencidas_ganhas",
            ),
        )

    def test_normalize_legacy_aliases(self) -> None:
        self.assertEqual(normalize_pipeline_stage("identificada"), "oportunidades")
        self.assertEqual(normalize_pipeline_stage("cotada"), "em_cotacao")
        self.assertEqual(normalize_pipeline_stage("proposta"), "proposta_enviada")
        self.assertEqual(normalize_pipeline_stage("analise"), "analise_edital")
        self.assertEqual(normalize_pipeline_stage("homologado"), "vencidas_ganhas")

    def test_normalize_unknown_defaults(self) -> None:
        self.assertEqual(normalize_pipeline_stage(""), DEFAULT_PIPELINE_STAGE)
        self.assertEqual(normalize_pipeline_stage("xyz"), DEFAULT_PIPELINE_STAGE)

    def test_migrate_pipeline_map_rewrites_stages(self) -> None:
        raw = {
            "A-1": {"control_number": "A-1", "stage": "identificada"},
            "B-2": {"stage": "cotada", "uf": "MG"},
            "C-3": "broken",
            "D-4": {"stage": "analise_edital"},
        }
        migrated = migrate_pipeline_map(raw)
        self.assertEqual(migrated["A-1"]["stage"], "oportunidades")
        self.assertEqual(migrated["B-2"]["stage"], "em_cotacao")
        self.assertEqual(migrated["B-2"]["uf"], "MG")
        self.assertEqual(migrated["C-3"]["stage"], DEFAULT_PIPELINE_STAGE)
        self.assertEqual(migrated["D-4"]["stage"], "analise_edital")

    def test_set_pipeline_stage_creates_and_moves(self) -> None:
        pipeline = set_pipeline_stage(
            {},
            "SIM-1",
            "analise_edital",
            meta={"uf": "MG", "executive_summary": "SSD"},
        )
        self.assertEqual(pipeline["SIM-1"]["stage"], "analise_edital")
        self.assertEqual(pipeline["SIM-1"]["uf"], "MG")
        moved = set_pipeline_stage(pipeline, "SIM-1", "vencidas_ganhas")
        self.assertEqual(moved["SIM-1"]["stage"], "vencidas_ganhas")

    def test_storage_key_stable(self) -> None:
        self.assertEqual(PIPELINE_STORAGE_KEY, "apex.dashboard.pipeline")

    def test_add_to_pipeline_defaults_to_oportunidades(self) -> None:
        pipeline = add_to_pipeline(
            {},
            "RADAR-1",
            meta={"uf": "MG", "executive_summary": "Notebooks"},
        )
        self.assertEqual(pipeline["RADAR-1"]["stage"], "oportunidades")
        self.assertEqual(pipeline["RADAR-1"]["uf"], "MG")
        moved = set_pipeline_stage(pipeline, "RADAR-1", "em_cotacao")
        readded = add_to_pipeline(moved, "RADAR-1")
        self.assertEqual(readded["RADAR-1"]["stage"], "oportunidades")
        self.assertEqual(readded["RADAR-1"]["uf"], "MG")


if __name__ == "__main__":
    unittest.main()
