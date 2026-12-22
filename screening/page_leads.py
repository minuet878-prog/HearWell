"""引言 (ADR 0076, spec #741 story 52): the line the bird says above each page's title.

The one place for every page's lead. Keyed by the page's URL name; a page with more than one
state (a link that no longer works, a form already sent) has a key of its own for each. The owner
reviewed every line on 2026-11-21; a new or changed lead goes to the owner before it goes live.
A lead with {name} takes the account's name.
"""

LEADS = {
    # 首頁 has none: its bubble is one line, as the canvas (spec #741's 實作中本人補充).
    # 問卷
    # The wizard and the answer page have no lead (the owner's 2026-11-27 walkthrough).
    "questionnaire_recommended": "照您的回答，這一份最適合。",
    # A result page's bubble is this one line, its title, with no lead (the owner, 2026-11-27).
    "result": "辛苦了，看看結果",
    # The same result opened again later (上次結果, 我的紀錄, a reload): views.common.JUST_SAVED.
    "result_reopened": "這是您這一次的結果",
    "guest_save": "這次的結果還在這支手機上。",
    # 紀錄
    "audiogram_import": "用 iPhone 做過聽力測試嗎？",
    "audiogram_import_preview": "存起來之前，先看一眼。",
    "audiogram_speech_banana": "看看哪些說話的聲音聽得到。",
    # 了解
    # #775: a draft until the owner has reviewed it.
    # 帳號
    "add_email": "留個 email，忘記密碼時才找得回帳號。",
    "email_confirm": "還差一步。",
    "email_confirmed": "謝謝您。",
    "email_confirm_invalid": "這個連結可能過期了。",
    "password_reset_sent": "請到信箱看看。",
    "password_reset_confirm": "最後一步了。",
    "password_reset_invalid": "這個連結可能過期了。",
    "sign_in_name": "快好了。",
    "google_same_email": "看起來您之前來過。",
    "reminder_cancel": "不想再收到提醒信嗎？",
    "reminder_cancelled": "好的。",
    "reminder_invalid": "這個連結可能過期了。",
    # 錯誤頁
    "server_error": "抱歉，請稍後再試一次。",
}


def page_lead(key, name=""):
    """The lead for this key; a missing key fails loudly rather than show an empty bubble."""
    return LEADS[key].format(name=name)
