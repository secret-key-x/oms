from app.web.nav import replace_url

BOOST = {"hx-boosted": "true"}


def h(referer, **extra):
    return {**BOOST, "referer": referer, **extra}


def test_action_redirecting_back_to_same_page_replaces_history_entry():
    assert replace_url(h("https://oms.test/tasks/T"), "/tasks/T", "msg=attachment_added") == "/tasks/T?msg=attachment_added"
    assert replace_url(h("https://oms.test/tasks/T?msg=old"), "/tasks/T", "msg=new") == "/tasks/T?msg=new"
    assert replace_url(h("https://oms.test/projects/P?view=board"), "/projects/P", "view=board&msg=task_moved") == "/projects/P?view=board&msg=task_moved"
    assert replace_url(h("https://oms.test/tasks/T"), "/tasks/T", "err=reason_required") == "/tasks/T?err=reason_required"
    assert replace_url(h("https://oms.test/tasks/T"), "/tasks/T", "") == "/tasks/T"  # повторне відкриття тієї самої адреси


def test_real_navigation_keeps_normal_history():
    assert replace_url(h("https://oms.test/projects"), "/projects/P", "") is None  # інша сторінка
    assert replace_url(h("https://oms.test/tasks"), "/tasks", "page=2") is None  # наступна сторінка списку
    assert replace_url(h("https://oms.test/tasks?status=open"), "/tasks", "status=overdue") is None  # інший фільтр
    assert replace_url(h("https://oms.test/projects/P?view=board"), "/projects/P", "view=list") is None


def test_only_boosted_requests_with_a_usable_referer():
    assert replace_url({"referer": "https://oms.test/tasks/T"}, "/tasks/T", "msg=x") is None  # звичайний запит
    assert replace_url({"hx-boosted": "false", "referer": "https://oms.test/tasks/T"}, "/tasks/T", "msg=x") is None
    assert replace_url(BOOST, "/tasks/T", "msg=x") is None  # без Referer
    assert replace_url(h("http://[bad"), "/tasks/T", "msg=x") is None  # некоректний Referer не ламає запит
    assert replace_url(h("https://oms.test/tasks/T"), "/tasks/T", "a=1\r\nX: y") is None  # без розщеплення заголовків
