"""Orquestração de tarefas automáticas: cliente x.ai (Grok) e Slack."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from config.settings import SettingsError
from src.modules.bidding.analyzer import (
    AnalyzerError,
    analyze_opportunities,
    render_report,
)
from src.modules.bidding.filters import filter_it_opportunities, select_best_opportunities
from src.modules.bidding.pncp_client import PncpClient, PncpError, window_bounds
from src.modules.grok_client import GrokClient, GrokError
from src.utils.slack import SlackLevel, SlackNotifier, SlackNotifyError

# Cliente de inferência da x.ai consumido pelo orquestrador.
XaiClient = GrokClient

_SLACK_TEXT_LIMIT = 1500


class TaskSpec(BaseModel):
    """Pedido executado pelo Grok e reportado no Slack."""

    model_config = ConfigDict(frozen=True)

    name: str
    prompt: str
    system: str | None = None


class TaskOutcome(BaseModel):
    """Resultado de uma tarefa. A falha de notificação não apaga a resposta do Grok."""

    model_config = ConfigDict(frozen=True)

    name: str
    ok: bool
    text: str = ""
    error: str = ""
    notified: bool = False
    notification_error: str = ""
    model: str | None = None
    completion_id: str | None = None


class Orchestrator:
    """Executa tarefas no Grok e publica status ou erro estruturado no Slack."""

    def __init__(
        self,
        xai_client: XaiClient | None = None,
        slack: SlackNotifier | None = None,
    ) -> None:
        self._xai_client = xai_client
        self._slack = slack

    def dispatch_bidding_report(
        self,
        data_inicial: str,
        data_final: str,
        *,
        tamanho_pagina: int = 10,
        limit: int = 5,
        pncp_client: PncpClient | None = None,
    ) -> TaskOutcome:
        """Consulta o PNCP, analisa as melhores oportunidades de TI e publica no Slack."""
        client = pncp_client or PncpClient()
        try:
            scan = client.consultar_periodo(
                data_final,
                tamanho_pagina=tamanho_pagina,
                data_inicial=data_inicial,
            )
            notices = scan.items
            start, end = window_bounds(data_inicial, data_final)
            matched = filter_it_opportunities(notices, start=start, end=end)
            best = select_best_opportunities(matched, limit=limit)
            truncated = scan.truncated
        except PncpError as exc:
            outcome = TaskOutcome(name="Licitações PNCP", ok=False, error=str(exc))
            return self._with_notice(
                outcome,
                lambda notifier: notifier.send_error(
                    title="Licitações PNCP",
                    error=exc,
                    context="consulta de propostas abertas",
                ),
            )

        if not best:
            report = render_report(
                data_inicial=data_inicial,
                data_final=data_final,
                scanned=len(notices),
                matched=0,
                analysis=None,
                truncated=truncated,
            )
            outcome = TaskOutcome(name="Licitações PNCP", ok=True, text=report)
            return self._with_notice(
                outcome,
                lambda notifier: notifier.send_status(
                    title="Licitações PNCP",
                    message=_clip(report, 2800),
                    level=SlackLevel.WARNING,
                ),
            )

        try:
            analysis = analyze_opportunities(best, self._client())
        except (SettingsError, GrokError, AnalyzerError) as exc:
            outcome = TaskOutcome(name="Licitações PNCP", ok=False, error=str(exc))
            return self._with_notice(
                outcome,
                lambda notifier: notifier.send_error(
                    title="Licitações PNCP",
                    error=exc,
                    context="análise de viabilidade",
                ),
            )

        report = render_report(
            data_inicial=data_inicial,
            data_final=data_final,
            scanned=len(notices),
            matched=len(matched),
            analysis=analysis,
            truncated=truncated,
        )
        outcome = TaskOutcome(
            name="Licitações PNCP",
            ok=True,
            text=report,
            model=analysis.model,
            completion_id=analysis.completion_id,
        )
        return self._with_notice(
            outcome,
            lambda notifier: notifier.send_status(
                title="Licitações PNCP",
                message=_clip(report, 2800),
                level=SlackLevel.SUCCESS,
            ),
        )

    def run(self, tasks: list[TaskSpec]) -> list[TaskOutcome]:
        outcomes = [self.run_task(task) for task in tasks]
        self._notify_summary(outcomes)
        return outcomes

    def run_task(self, task: TaskSpec) -> TaskOutcome:
        name = task.name.strip() or "tarefa"
        try:
            completion = self._client().complete(task.prompt, system=task.system)
        except (SettingsError, GrokError) as exc:
            outcome = TaskOutcome(name=name, ok=False, error=str(exc))
            return self._with_notice(
                outcome,
                lambda notifier: notifier.send_error(
                    title=f"Tarefa {name}",
                    error=exc,
                    context=name,
                ),
            )

        outcome = TaskOutcome(
            name=name,
            ok=True,
            text=completion.text,
            model=completion.model,
            completion_id=completion.id,
        )
        body = _clip(completion.text) or "_O Grok não devolveu texto._"
        meta = f"\n`{completion.model}` · `{completion.id}`"
        return self._with_notice(
            outcome,
            lambda notifier: notifier.send_status(
                title=f"Tarefa {name}",
                message=body + meta,
                level=SlackLevel.SUCCESS,
            ),
        )

    def _client(self) -> XaiClient:
        if self._xai_client is None:
            self._xai_client = XaiClient()
        return self._xai_client

    def _notifier(self) -> SlackNotifier:
        if self._slack is None:
            self._slack = SlackNotifier()
        return self._slack

    def _with_notice(self, outcome: TaskOutcome, send) -> TaskOutcome:
        try:
            send(self._notifier())
        except (SettingsError, SlackNotifyError) as exc:
            return outcome.model_copy(
                update={"notified": False, "notification_error": str(exc)}
            )
        return outcome.model_copy(update={"notified": True, "notification_error": ""})

    def _notify_summary(self, outcomes: list[TaskOutcome]) -> None:
        total = len(outcomes)
        succeeded = sum(1 for outcome in outcomes if outcome.ok)
        failed = total - succeeded
        if failed == 0:
            level = SlackLevel.SUCCESS
        elif succeeded == 0:
            level = SlackLevel.ERROR
        else:
            level = SlackLevel.WARNING
        lines = [
            f"Lote concluído: {total} tarefas, {succeeded} ok, {failed} falhas."
        ]
        for outcome in outcomes:
            mark = "ok" if outcome.ok else "falha"
            lines.append(f"• `{outcome.name}` — {mark}")
        try:
            self._notifier().send_status(
                title="Orquestrador",
                message="\n".join(lines),
                level=level,
            )
        except (SettingsError, SlackNotifyError):
            return


def _clip(text: str, limit: int = _SLACK_TEXT_LIMIT) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1] + "…"
