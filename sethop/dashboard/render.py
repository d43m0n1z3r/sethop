"""Top-level pure frame and snapshot renderers (no blessed dependency)."""

from __future__ import annotations

from typing import List

from .views import (
    RenderState,
    overlay_password_popup,
    render_analytics_view,
    render_diagnostics_view,
    render_header,
    render_help_view,
    render_logs_view,
    render_main_view,
    render_output_view,
    render_services_panel,
    render_telemetry_panel,
    render_warp_panel,
)
from .widgets import join_columns


def render_frame(state: RenderState, width: int, height: int) -> List[str]:
    width = max(44, width)
    height = max(16, height)
    state.hit_boxes = []
    if state.view == "output":
        lines = render_output_view(state, width, height)
    elif state.view == "logs":
        lines = render_logs_view(state, width, height)
    elif state.view == "analytics":
        lines = render_analytics_view(state, width, height)
    elif state.view == "diagnostics":
        lines = render_diagnostics_view(state, width, height)
    elif state.view == "help":
        lines = render_help_view(state, width, height)
    else:
        lines = render_main_view(state, width, height)
    if state.password_prompt is not None:
        lines = overlay_password_popup(lines, state.password_prompt, width, height)
    return lines


def render_once(state: RenderState, width: int = 96) -> str:
    w = max(48, min(116, width))
    state.snapshot_mode = True
    state.hit_boxes = []
    lines = render_header(state, w)
    lines.append("")
    panel_h = 7
    if w >= 72:
        gap = 2
        left_w = (w - gap) // 2
        right_w = w - gap - left_w
        lines.extend(
            join_columns(
                render_warp_panel(state, left_w, panel_h),
                render_services_panel(state, right_w, panel_h),
                left_w,
                right_w,
                gap=gap,
            )
        )
    else:
        lines.extend(render_warp_panel(state, w, panel_h))
        lines.append("")
        lines.extend(render_services_panel(state, w, panel_h))
    lines.append("")
    lines.extend(render_telemetry_panel(state, w))
    return "\n".join(lines)


__all__ = ["render_frame", "render_once"]
