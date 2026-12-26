"""Widget branding: ReachAI footer URL and default teal accent."""
from app.api.widget import _INLINE_WIDGET_JS
from app.core.branding import DEFAULT_BRAND_PRIMARY, WIDGET_POWERED_BY_URL


def test_inline_widget_footer_points_to_reachai_site():
    assert "moniatira.github.io/bookring" not in _INLINE_WIDGET_JS
    assert "bookring" not in _INLINE_WIDGET_JS.lower()
    assert WIDGET_POWERED_BY_URL in _INLINE_WIDGET_JS
    assert "Powered by" in _INLINE_WIDGET_JS
    assert "ReachAI" in _INLINE_WIDGET_JS


def test_inline_widget_default_accent_is_reachai_teal():
    assert DEFAULT_BRAND_PRIMARY == "#175A74"
    assert "#175A74" in _INLINE_WIDGET_JS
    assert "#534AB7" not in _INLINE_WIDGET_JS
    assert "#534ab7" not in _INLINE_WIDGET_JS.lower()


def test_demo_salon_widget_uses_teal_and_reachai_footer(client):
    response = client.get("/v1/widget/demo-salon.js")
    assert response.status_code == 200
    body = response.text
    assert '"primaryColor": "#175A74"' in body
    assert "https://reachaiapp.com/?utm_source=widget&utm_medium=referral" in body
    assert "moniatira.github.io/bookring" not in body
    assert "#534AB7" not in body
