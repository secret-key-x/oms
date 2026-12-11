"""Перевірки статичних файлів інтерфейсу: відгук на натискання, відсутність зайвих анімацій, індикатор завантаження."""
import re
from pathlib import Path

WEB = Path(__file__).parent.parent / "app/web"
css = (WEB / "static/app.css").read_text()
js = (WEB / "static/ux.js").read_text()
base = (WEB / "templates/base.html").read_text()
sw = (WEB / "static/sw.js").read_text()


def test_tap_highlight_is_replaced_by_light_press_feedback():
    assert "-webkit-tap-highlight-color: transparent" in css  # прибрано сіре виділення браузера
    assert "touch-action: manipulation" in css  # без затримки й подвійного дотику для масштабу
    press = re.search(r"\.btn:active\s*\{[^}]*\}", css).group(0)
    assert "var(--accent-soft)" in press and "scale(.985)" in press  # колір бренду, ледь помітне втискання
    assert ".tabbar a:active" in css and "a.card:active" in css


def test_no_page_enter_animations_or_dimming():
    """Це робочий інструмент: перемикання вкладок не анімується, екран не затемнюється під час завантаження."""
    assert "oms-rise" not in css and "oms-fade-in" not in css
    assert "@view-transition" not in css and "view-transition-name" not in css and "::view-transition" not in css
    assert "is-loading" not in css and "is-loading" not in js
    assert not re.search(r"\.main\s*>[^{]*\{[^}]*animation", css)
    assert "globalViewTransitions" not in base  # HTMX не запускає свій перехід (він за замовчуванням плавно розчиняє екран)


def test_reduced_motion_block_exists():
    assert "@media (prefers-reduced-motion: reduce)" in css


def test_loading_feedback_is_quiet_and_wired_in():
    assert ".topprogress" in css and ".btn.is-busy" in css
    assert not re.search(r"\.btn\.is-busy\s*\{[^}]*opacity", css)  # кнопка не тьмяніє «застиглою»
    assert 'name="htmx-config"' in base and "defaultSettleDelay" in base and '"scrollIntoViewOnBoost":false' in base
    assert "SHOW_AFTER_MS = 400" in js and "BUSY_VISUAL_MS = 500" in js  # нічого не показуємо для нормальних переходів
    assert "/static/ux.js" in base and "/static/ux.js" in sw
    assert int(re.search(r'oms-v(\d+)', sw).group(1)) >= 9  # кеш оновлюється, старий ux.js не лишається


def test_ux_script_is_csp_safe():
    assert "innerHTML" not in js and "eval(" not in js and "document.write" not in js
    assert "document.documentElement.appendChild" in js  # індикатор живе поза body і переживає заміну вмісту HTMX


def test_back_links_are_context_aware_and_upload_keeps_scroll():
    """Посилання «←» ведуть туди, звідки прийшли (ux.js підставляє адресу), і форма завантаження файлу не перезавантажує сторінку."""
    for name, text in (("task_detail.html", '<a href="/tasks" data-back>'), ("project_board.html", '<a href="/projects" data-back>'),
                       ("department_detail.html", '<a href="/departments" data-back>'), ("task_new.html", '<a href="/tasks" data-back>')):
        assert text in (WEB / "templates" / name).read_text(), name
    attachments = WEB / "templates/_task_attachments.html"
    if attachments.exists():
        form = attachments.read_text().split('enctype="multipart/form-data"')[1].split(">")[0]
        assert "hx-boost" not in form  # іде через плавну навігацію: без білого мигання, позиція прокрутки зберігається
    main = (WEB.parent / "main.py").read_text()
    assert "HX-Replace-Url" in main and "navigation.replace_url" in main and (WEB / "nav.py").exists()
    assert "oms-nav" in js and "data-back" in js and "pendingFromForm" in js
