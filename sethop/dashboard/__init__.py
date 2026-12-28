"""Modular terminal dashboard package for sethop."""

from .render import render_frame, render_once
from .theme import THEME_NAMES, set_color_enabled, set_theme, style
from .views import ActivityEntry, CommandOutput, QuickAction, RenderState

__all__ = [
    "ActivityEntry",
    "CommandOutput",
    "QuickAction",
    "RenderState",
    "THEME_NAMES",
    "render_frame",
    "render_once",
    "set_color_enabled",
    "set_theme",
    "style",
]
