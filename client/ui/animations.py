"""Fluid Qt property animations for Cosmos-style transitions."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

from shared.design_tokens import MOTION


def fade_in(
    widget: QWidget,
    duration: int = MOTION["fast_ms"],
    curve: QEasingCurve.Type = QEasingCurve.Type.OutCubic,
) -> QPropertyAnimation:
    """Smoothly fade a widget in, then remove the opacity effect for crisp rendering."""
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)

    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(curve)

    def _cleanup() -> None:
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)

    anim.finished.connect(_cleanup)
    widget._active_fade_anim = anim  # type: ignore[attr-defined]
    anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
    return anim


def animate_width(
    widget: QWidget,
    start_w: int,
    end_w: int,
    duration: int = MOTION["base_ms"],
    on_finished=None,
) -> QPropertyAnimation:
    """Smoothly collapse or expand a panel's width."""
    anim = QPropertyAnimation(widget, b"maximumWidth", widget)
    anim.setDuration(duration)
    anim.setStartValue(start_w)
    anim.setEndValue(end_w)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _sync_min(val) -> None:
        widget.setMinimumWidth(int(val))

    anim.valueChanged.connect(_sync_min)
    if on_finished is not None:
        anim.finished.connect(on_finished)
    widget._active_width_anim = anim  # type: ignore[attr-defined]
    anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
    return anim
