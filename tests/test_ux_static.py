"""Перевірки статичних файлів інтерфейсу: відгук на натискання, анімації переходів, індикатор завантаження."""
import re
from pathlib import Path

WEB = Path(__file__).parent.parent / "app/web"
css = (WEB / "static/app.css").read_text()
js = (WEB / "static/ux.js").read_text()
base = (WEB / "templates/base.html").read_text()
sw = (WEB / "static/sw.js").read_text()


def test_tap_highlight_is_replaced_by_own_press_feedback():
    assert "-webkit-tap-highlight-color: transparent" in css  # прибрано сіре виділення браузера
    assert "touch-action: manipulation" in css  # без затримки й подвійного дотику для масштабу
    assert re.search(r"\.btn:active\s*\{[^}]*scale\(", css) and ".tabbar a:active" in css and "a.card:active" in css
    assert "var(--accent-soft)" in re.search(r"\.btn:active\s*\{[^}]*\}", css).group(0)  # колір бренду, а не сірий


def test_page_transitions_and_enter_animation():
    assert "@view-transition { navigation: auto; }" in css
    assert all(f"view-transition-name: oms-{n}" in css for n in ("sidebar", "topbar", "tabbar"))  # меню лишається на місці
    assert ".main > :not(.fab)" in css  # кнопка «+» (position: fixed) не анімується, щоб не «стрибала»
    assert "oms-rise" in css and "cubic-bezier" in css
    # contain-блок для fixed: назви переходів не ставимо на .main, інакше «+» прив'яжеться до нього
    assert not re.search(r"\.main\s*\{[^}]*view-transition-name", css)


def test_reduced_motion_disables_animations():
    block = css.split("@media (prefers-reduced-motion: reduce)")[1]
    assert "animation: none !important" in block and "::view-transition-new(*)" in block and "transform: none" in block


def test_loading_feedback_is_wired_in():
    assert ".topprogress" in css and "body.is-loading .main" in css and ".btn.is-busy" in css
    assert 'name="htmx-config"' in base and "globalViewTransitions" in base  # плавна навігація HTMX
    assert '/static/ux.js' in base and '/static/ux.js' in sw  # скрипт підключено й кешується service worker-ом
    assert re.search(r'VERSION = "oms-v(\d+)"', sw) and int(re.search(r'oms-v(\d+)', sw).group(1)) >= 7  # кеш оновлюється


def test_ux_script_is_csp_safe():
    assert "innerHTML" not in js and "eval(" not in js and "document.write" not in js
    assert "document.documentElement.appendChild" in js  # індикатор живе поза body і переживає заміну вмісту HTMX
