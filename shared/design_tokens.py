"""Shared design tokens for TCP Messenger (Web + PySide6 Desktop).

Single source of truth for typography, 8px spacing scale, radii, shadows,
motion timings, icon/avatar sizes, and WCAG AA semantic color palettes.
"""

from __future__ import annotations

ICON_STROKE_WIDTH = 1.75

ICON_SIZES: dict[str, int] = {
    "sm": 16,
    "md": 18,
    "lg": 24,
}

AVATAR_SIZES: dict[str, int] = {
    "sm": 32,
    "md": 36,
    "lg": 40,
}

RADII: dict[str, int] = {
    "sm": 8,
    "md": 12,
    "lg": 18,
    "pill": 999,
}

# 8px spacing scale (with 4px half-step for tight inline gaps)
SPACING: dict[str, int] = {
    "xs": 4,
    "sm": 8,
    "md": 16,
    "lg": 24,
    "xl": 32,
}

TYPE_SCALE: dict[str, dict[str, int]] = {
    "title": {"size": 20, "line_height": 28, "weight": 700},
    "heading": {"size": 16, "line_height": 22, "weight": 600},
    "body": {"size": 14, "line_height": 20, "weight": 400},
    "caption": {"size": 11, "line_height": 16, "weight": 600},
}

FONT_SIZES: dict[str, int] = {
    "xs": TYPE_SCALE["caption"]["size"],
    "sm": 12,
    "md": TYPE_SCALE["body"]["size"],
    "lg": TYPE_SCALE["heading"]["size"],
    "xl": TYPE_SCALE["title"]["size"],
}

MOTION: dict[str, Any] = {
    "fast_ms": 120,
    "base_ms": 200,
    "slow_ms": 320,
    "easing": "ease-out",
}

SHADOWS: dict[str, dict[str, str]] = {
    "light": {
        "sm": "0 2px 8px rgba(17, 17, 16, 0.06)",
        "md": "0 6px 20px rgba(17, 17, 16, 0.10)",
        "lg": "0 12px 32px rgba(17, 17, 16, 0.14)",
    },
    "dark": {
        "sm": "0 2px 8px rgba(0, 0, 0, 0.30)",
        "md": "0 8px 24px rgba(0, 0, 0, 0.42)",
        "lg": "0 14px 36px rgba(0, 0, 0, 0.56)",
    },
}

PALETTES: dict[str, dict[str, str]] = {
    "light": {
        "bg_app": "#F7F4ED",
        "bg_surface": "#FFFFFF",
        "bg_card": "#EFECE5",
        "bg_input": "#EFECE5",
        "bg_hover": "#E6E1D7",
        "bg_active_row": "#EAE5DA",
        "border": "#DDD6CA",
        "text_primary": "#111110",
        "text_secondary": "#57524B",
        "text_muted": "#5F5A52",
        "bubble_out": "#EFECE5",
        "bubble_out_text": "#111110",
        "bubble_out_meta": "#57524B",
        "bubble_in": "#EFECE5",
        "bubble_in_text": "#111110",
        "bubble_in_meta": "#57524B",
        "btn_primary": "#111110",
        "btn_primary_hover": "#2B2A28",
        "btn_primary_pressed": "#3E3C39",
        "btn_primary_text": "#F7F4ED",
        "accent": "#0066CC",
        "accent_hover": "#0052A3",
        "accent_pressed": "#003D7A",
        "accent_text": "#FFFFFF",
        "success": "#1B7A34",
        "success_hover": "#156329",
        "success_pressed": "#104C1F",
        "success_text": "#FFFFFF",
        "warning": "#9A4A04",
        "warning_hover": "#7D3B03",
        "warning_pressed": "#612D02",
        "warning_text": "#FFFFFF",
        "danger": "#C81E3A",
        "danger_hover": "#A6162E",
        "danger_pressed": "#851024",
        "danger_text": "#FFFFFF",
        "online": "#1B7A34",
        "rtt_good": "#1B7A34",
        "rtt_warn": "#9A4A04",
        "rtt_bad": "#C81E3A",
        "admin": "#6D28D9",
        "admin_hover": "#5B21B6",
        "admin_pressed": "#4C1D95",
        "admin_text": "#FFFFFF",
        "sys_bg": "#EFECE5",
        "sys_admin_bg": "#EFE9FB",
    },
    "dark": {
        "bg_app": "#0B0B0A",
        "bg_surface": "#151513",
        "bg_card": "#1E1E1B",
        "bg_input": "#1E1E1B",
        "bg_hover": "#282723",
        "bg_active_row": "#252420",
        "border": "#2E2D29",
        "text_primary": "#F5F2EB",
        "text_secondary": "#ADA79E",
        "text_muted": "#9D978E",
        "bubble_out": "#1E1E1B",
        "bubble_out_text": "#F5F2EB",
        "bubble_out_meta": "#ADA79E",
        "bubble_in": "#1E1E1B",
        "bubble_in_text": "#F5F2EB",
        "bubble_in_meta": "#ADA79E",
        "btn_primary": "#F5F2EB",
        "btn_primary_hover": "#DFDBD0",
        "btn_primary_pressed": "#C9C4B8",
        "btn_primary_text": "#111110",
        "accent": "#4DA6FF",
        "accent_hover": "#6BB6FF",
        "accent_pressed": "#8AC6FF",
        "accent_text": "#0B0B0A",
        "success": "#38B256",
        "success_hover": "#4EC46A",
        "success_pressed": "#6BD182",
        "success_text": "#0B0B0A",
        "warning": "#F5A623",
        "warning_hover": "#F7B74D",
        "warning_pressed": "#F9C876",
        "warning_text": "#0B0B0A",
        "danger": "#D93848",
        "danger_hover": "#C02A39",
        "danger_pressed": "#A3202D",
        "danger_text": "#FFFFFF",
        "online": "#38B256",
        "rtt_good": "#38B256",
        "rtt_warn": "#F5A623",
        "rtt_bad": "#F26D7A",
        "admin": "#A78BFA",
        "admin_hover": "#B8A2FB",
        "admin_pressed": "#C9B9FC",
        "admin_text": "#0B0B0A",
        "sys_bg": "#1E1E1B",
        "sys_admin_bg": "#2B1E44",
    },
}
