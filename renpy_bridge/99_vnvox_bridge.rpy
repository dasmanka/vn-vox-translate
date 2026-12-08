# VN-VOX-BRIDGE-MANAGED
# Non-destructive 1-file accessibility & live translation hook for Ren'Py 7 (Python 2.7) and Ren'Py 8 (Python 3.9+).
# Installed and safely removed in 1 click by VN-Vox & Translate.

init 999 python:
    import json
    import threading
    import time

    try:
        from urllib.request import Request, urlopen
    except ImportError:
        from urllib2 import Request, urlopen

    try:
        _VNVOX_STR_TYPE = basestring
    except NameError:
        _VNVOX_STR_TYPE = str

    _VNVOX_URL = "http://127.0.0.1:17420/api/hook"
    _VNVOX_SYNC_URL = "http://127.0.0.1:17420/api/translate_sync"
    _VNVOX_SYNC_TRANSLATE = False
    _VNVOX_ASYNC_TIMEOUT = 0.4
    _VNVOX_SYNC_TIMEOUT = 2.5

    _vnvox_state = {
        "last_speaker": None,
        "last_speaker_ts": 0.0,
        "last_handled_text": None,
        "last_handled_ts": 0.0,
    }

    def _vnvox_safe_str(val, default=""):
        if val is None:
            return default
        if isinstance(val, _VNVOX_STR_TYPE):
            return val
        try:
            return str(val)
        except Exception:
            return default

    def _vnvox_extract_speaker(who):
        if who is None:
            return None
        if isinstance(who, _VNVOX_STR_TYPE):
            return who if who.strip() else None
        name = getattr(who, "name", None)
        if name is None:
            return None
        name_str = _vnvox_safe_str(name, "")
        return name_str if name_str.strip() else None

    def _vnvox_build_payload(speaker, text):
        game_name = _vnvox_safe_str(getattr(config, "name", "renpy_game"), "renpy_game")
        try:
            pref_lang = getattr(_preferences, "language", "default")
        except Exception:
            pref_lang = "default"
        lang_str = _vnvox_safe_str(pref_lang or "default", "default")
        return json.dumps({
            "game_id": game_name,
            "speaker": speaker,
            "text": text,
            "lang": lang_str,
        }).encode("utf-8")

    def _vnvox_emit_async(speaker, text):
        payload = _vnvox_build_payload(speaker, text)

        def _worker():
            try:
                req = Request(
                    _VNVOX_URL,
                    data=payload,
                    headers={"Content-Type": "application/json"},
                )
                urlopen(req, timeout=_VNVOX_ASYNC_TIMEOUT).read()
            except Exception:
                pass  # If VN-Vox is closed, the game continues with 0.0 ms lag.

        t = threading.Thread(target=_worker)
        t.daemon = True
        t.start()

    def _vnvox_translate_sync(speaker, text):
        payload = _vnvox_build_payload(speaker, text)
        try:
            req = Request(
                _VNVOX_SYNC_URL,
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            resp = urlopen(req, timeout=_VNVOX_SYNC_TIMEOUT)
            raw = resp.read()
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", "ignore")
            data = json.loads(raw)
            translated = data.get("translated_text")
            if isinstance(translated, _VNVOX_STR_TYPE) and translated.strip():
                return translated
        except Exception:
            pass
        return None

    _vnvox_prev_say_cb = getattr(config, "say_arguments_callback", None)
    if getattr(_vnvox_prev_say_cb, "_vnvox_managed", False):
        _vnvox_prev_say_cb = getattr(_vnvox_prev_say_cb, "_vnvox_prev", None)

    def _vnvox_say_callback(who, *args, **kwargs):
        if callable(_vnvox_prev_say_cb):
            try:
                res = _vnvox_prev_say_cb(who, *args, **kwargs)
                if isinstance(res, tuple) and len(res) == 2:
                    args, kwargs = res
            except Exception:
                pass

        try:
            speaker_name = _vnvox_extract_speaker(who)
            now = time.time()
            _vnvox_state["last_speaker"] = speaker_name
            _vnvox_state["last_speaker_ts"] = now

            has_pos_what = bool(args) and isinstance(args[0], _VNVOX_STR_TYPE)
            has_kw_what = (not has_pos_what) and isinstance(kwargs.get("what"), _VNVOX_STR_TYPE)
            what = args[0] if has_pos_what else (kwargs.get("what", "") if has_kw_what else "")

            if isinstance(what, _VNVOX_STR_TYPE) and what.strip():
                _vnvox_state["last_handled_text"] = what
                _vnvox_state["last_handled_ts"] = now
                if _VNVOX_SYNC_TRANSLATE:
                    translated = _vnvox_translate_sync(speaker_name, what)
                    if translated is not None:
                        _vnvox_state["last_handled_text"] = translated
                        if has_pos_what:
                            args = (translated,) + tuple(args[1:])
                        elif has_kw_what:
                            kwargs = dict(kwargs)
                            kwargs["what"] = translated
                else:
                    _vnvox_emit_async(speaker_name, what)
        except Exception:
            pass

        return args, kwargs

    _vnvox_say_callback._vnvox_managed = True
    _vnvox_say_callback._vnvox_prev = _vnvox_prev_say_cb
    config.say_arguments_callback = _vnvox_say_callback

    _vnvox_prev_text_filter = getattr(config, "say_menu_text_filter", None)
    if getattr(_vnvox_prev_text_filter, "_vnvox_managed", False):
        _vnvox_prev_text_filter = getattr(_vnvox_prev_text_filter, "_vnvox_prev", None)

    def _vnvox_text_filter(text):
        if callable(_vnvox_prev_text_filter):
            try:
                filtered = _vnvox_prev_text_filter(text)
                if isinstance(filtered, _VNVOX_STR_TYPE):
                    text = filtered
            except Exception:
                pass

        try:
            if isinstance(text, _VNVOX_STR_TYPE) and text.strip():
                now = time.time()
                already_handled = (
                    text == _vnvox_state.get("last_handled_text")
                    and (now - float(_vnvox_state.get("last_handled_ts") or 0.0)) < 0.75
                )
                if not already_handled:
                    speaker_name = None
                    if (now - float(_vnvox_state.get("last_speaker_ts") or 0.0)) < 2.0:
                        speaker_name = _vnvox_state.get("last_speaker")
                    _vnvox_state["last_handled_text"] = text
                    _vnvox_state["last_handled_ts"] = now
                    if _VNVOX_SYNC_TRANSLATE:
                        translated = _vnvox_translate_sync(speaker_name, text)
                        if translated is not None:
                            _vnvox_state["last_handled_text"] = translated
                            return translated
                    else:
                        _vnvox_emit_async(speaker_name, text)
        except Exception:
            pass

        return text

    _vnvox_text_filter._vnvox_managed = True
    _vnvox_text_filter._vnvox_prev = _vnvox_prev_text_filter
    config.say_menu_text_filter = _vnvox_text_filter
