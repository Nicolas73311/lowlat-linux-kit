#!/usr/bin/env python3
"""Card do Soda Arcade no painel GTK do lowlat.

O card publica o link atual do compartilhamento como uma sala ``parsec`` no
Soda Arcade. A lógica de HTTP, keyring e state fica em
``soda_arcade_publish.py``; aqui só há formulário, status e orquestração.

GTK3 não é thread-safe: leituras de widgets acontecem sempre na main thread e
as operações lentas (rede, keyring, state) rodam em ``threading.Thread`` com
retorno via ``GLib.idle_add``.
"""
import os
import sys
import threading

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

try:
    import soda_arcade_publish as soda
except ImportError:  # rodando direto do repo: script ainda em ../scripts
    _SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts")
    if os.path.isdir(_SCRIPTS) and _SCRIPTS not in sys.path:
        sys.path.insert(0, _SCRIPTS)
    import soda_arcade_publish as soda

MIN_NAME = 3
MAX_NAME = 50
MIN_GUESTS = 1
MAX_GUESTS = 20
DEFAULT_GUESTS = 4
MAX_DESCRIPTION = 500


# ---------- helpers puros (testáveis sem GTK) ----------
def validate_form(name, game="", tags=None, user_limit=DEFAULT_GUESTS, description=""):
    """Normaliza e valida o formulário do card; levanta ``soda.SodaError``."""
    cleaned_name = soda._clean_text(
        name, "name", min_len=MIN_NAME, max_len=MAX_NAME, required=True
    )
    cleaned_game = soda._clean_text(game, "game", max_len=50)
    cleaned_description = soda._clean_text(
        description, "details/description", max_len=MAX_DESCRIPTION
    )
    parsed_tags = soda.parse_tags(tags)
    try:
        limit = int(user_limit)
    except (TypeError, ValueError):
        raise soda.SodaError("limite de convidados deve ser um inteiro") from None
    if not MIN_GUESTS <= limit <= MAX_GUESTS:
        raise soda.SodaError(
            "limite de convidados deve ficar entre %d e %d"
            % (MIN_GUESTS, MAX_GUESTS)
        )
    return {
        "name": cleaned_name,
        "game": cleaned_game,
        "tags": parsed_tags,
        "user_limit": limit,
        "description": cleaned_description,
    }


def build_v2_from_form(share, form):
    """Monta o body v2 a partir do formulário usando a validação do script."""
    return soda.build_v2_room_payload(
        share,
        name=form.get("name"),
        game=form.get("game", ""),
        tags=form.get("tags", []),
        description=form.get("description", ""),
        user_limit=form.get("user_limit", DEFAULT_GUESTS),
    )


def publish_ready(link, share_enabled, name):
    """Publicar só fica habilitado com link ativo e nome no intervalo 3–50."""
    text = "" if name is None else str(name).strip()
    return bool(link) and bool(share_enabled) and MIN_NAME <= len(text) <= MAX_NAME


def publish_blocker(link, share_enabled, room_state):
    """Mensagem que impede uma publicação, ou None quando está tudo certo."""
    if room_state:
        api = room_state.get("api", "?")
        room_id = room_state.get("id", "?")
        return (
            "Já existe uma sala publicada (%s id %s); use Encerrar antes de "
            "publicar outra." % (api, room_id)
        )
    if not link:
        return "Nenhum link de compartilhamento; ative COMPARTILHAR antes de publicar."
    if not share_enabled:
        return "O compartilhamento está desligado; ative-o antes de publicar."
    return None


def format_status(connected, room=None, share_enabled=False, expired=False, busy=None):
    """Devolve headline, texto/estilo do pill e detalhe para o card."""
    if room:
        name = room.get("name") or "(sem nome)"
        room_id = room.get("id", "?")
        api = str(room.get("api", "?")).upper()
        headline = "Sala publicada"
        pill_text = "live"
        pill_class = "pill-live"
        parts = ["%s (id %s)" % (name, room_id), "API %s" % api]
        if expired:
            parts.append("sessão expirada; entre de novo para encerrar")
        elif not connected:
            parts.append("não conectado; entre para encerrar")
        if not share_enabled:
            parts.append(
                "compartilhamento desligado: a sala não recebe link novo, "
                "mas Encerrar continua disponível"
            )
        detail = " • ".join(parts)
    elif expired:
        headline = "Sessão expirada"
        pill_text = "expirado"
        pill_class = "pill-warn"
        detail = "Entre de novo para publicar ou encerrar; o token não foi apagado."
    elif connected:
        headline = "Conectado"
        pill_text = "on"
        pill_class = "pill-on"
        detail = (
            "Pronto para publicar o link atual do compartilhamento."
            if share_enabled
            else "Compartilhamento desligado; ative em COMPARTILHAR para publicar."
        )
    else:
        headline = "Não conectado"
        pill_text = "off"
        pill_class = "pill-off"
        detail = "Entre com as credenciais do client app do Soda Arcade."
    if busy:
        detail = "%s • %s" % (busy, detail)
    return {
        "headline": headline,
        "pill_text": pill_text,
        "pill_class": pill_class,
        "detail": detail,
    }


def is_auth_error(error):
    """401 em publish/close costuma ser token expirado, não credencial errada."""
    return isinstance(error, soda.SodaError) and getattr(error, "status", None) == 401


def error_text(error, secrets=()):
    """Redige segredos (token, client secret, segredo do link) na mensagem."""
    return soda._redact(str(error), tuple(secret for secret in secrets if secret))


# ---------- card GTK ----------
class SodaArcadeCard:
    def __init__(self, app, parent):
        self.app = app
        self._link = ""
        self._share_enabled = False
        self._share_sig = None
        self._connected = False
        self._expired = False
        self._room = None
        self._busy = None
        self._client_id = ""
        self._email = ""
        self._creds_loaded = False
        self._status_sig = None

        self.card = app.card(parent)
        app.section(self.card, "SODA ARCADE")

        head = Gtk.Box(spacing=8)
        self.status = Gtk.Label(label="Não conectado", xalign=0)
        self.status.get_style_context().add_class("app-title")
        head.pack_start(self.status, False, False, 0)
        self.pill = Gtk.Label(label="off")
        self.pill.get_style_context().add_class("pill")
        self.pill.get_style_context().add_class("pill-off")
        head.pack_start(self.pill, False, False, 0)
        self.card.pack_start(head, False, False, 0)

        self.detail = app.label(self.card, "", "muted")

        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        self.name_entry = Gtk.Entry()
        self.name_entry.set_placeholder_text("Nome da sala (3–50)")
        self.name_entry.set_max_length(MAX_NAME)
        self.name_entry.connect("changed", lambda *_: self._update_sensitivity())
        self.game_entry = Gtk.Entry()
        self.game_entry.set_placeholder_text("Jogo (opcional)")
        self.game_entry.set_max_length(50)
        self.game_entry.set_text("lowlat")
        self.tags_entry = Gtk.Entry()
        self.tags_entry.set_placeholder_text("Fighting, Competitive (até 5)")
        self.limit_spin = Gtk.SpinButton.new_with_range(
            MIN_GUESTS, MAX_GUESTS, 1
        )
        self.limit_spin.set_value(DEFAULT_GUESTS)
        self.desc_entry = Gtk.Entry()
        self.desc_entry.set_placeholder_text("Descrição opcional")
        self.desc_entry.set_max_length(MAX_DESCRIPTION)

        for row, (caption, widget) in enumerate(
            (
                ("Nome da sala", self.name_entry),
                ("Jogo", self.game_entry),
                ("Categoria/tags", self.tags_entry),
                ("Limite de convidados", self.limit_spin),
                ("Descrição", self.desc_entry),
            )
        ):
            label = Gtk.Label(label=caption, xalign=0)
            label.get_style_context().add_class("muted")
            grid.attach(label, 0, row, 1, 1)
            widget.set_hexpand(True)
            grid.attach(widget, 1, row, 1, 1)
        self.card.pack_start(grid, False, False, 0)

        account_row = Gtk.Box(spacing=8)
        self.login_button = app.button(
            account_row, "Entrar", self.open_login, cls="primary"
        )
        self.logout_button = app.button(account_row, "Sair", self.logout)
        self.logout_button.set_sensitive(False)
        self.card.pack_start(account_row, False, False, 0)

        action_row = Gtk.Box(spacing=8)
        self.publish_button = app.button(
            action_row, "Publicar", self.publish, cls="primary"
        )
        self.publish_button.set_sensitive(False)
        self.close_button = app.button(
            action_row, "Encerrar", self.close, cls="danger"
        )
        self.close_button.set_sensitive(False)
        self.card.pack_start(action_row, False, False, 0)

        app.label(
            self.card,
            "Publicar usa o link atual do COMPARTILHAR. O v2 (nome, jogo e "
            "tags) é experimental; se falhar, use o v1 pela CLI ou o site.",
            "muted",
        )
        app.label(
            self.card,
            "O token fica no keyring (secret-tool); a senha nunca é salva.",
            "muted",
        )

        self._refresh_status()
        threading.Thread(target=self._load_initial, daemon=True).start()

    # ---------- status e sensibilidade ----------
    def _refresh_status(self):
        info = format_status(
            self._connected,
            room=self._room,
            share_enabled=self._share_enabled,
            expired=self._expired,
            busy=self._busy,
        )
        signature = (
            info["headline"],
            info["pill_text"],
            info["pill_class"],
            info["detail"],
        )
        if signature == self._status_sig:
            return
        self._status_sig = signature
        self.status.set_text(info["headline"])
        self.pill.set_text(info["pill_text"])
        style = self.pill.get_style_context()
        for cls in ("pill-on", "pill-off", "pill-warn", "pill-live"):
            style.remove_class(cls)
        style.add_class(info["pill_class"])
        self.detail.set_text(info["detail"])

    def _update_sensitivity(self):
        busy = self._busy is not None
        ready = publish_ready(
            self._link, self._share_enabled, self.name_entry.get_text()
        )
        self.publish_button.set_sensitive(not busy and ready)
        if not ready:
            self.publish_button.set_tooltip_text(
                "Ative COMPARTILHAR e informe um nome de 3–50 caracteres."
            )
        else:
            self.publish_button.set_tooltip_text(
                "Publica o link atual do compartilhamento no Soda Arcade (v2)."
            )
        self.login_button.set_sensitive(not busy)
        self.logout_button.set_sensitive(not busy and self._connected)
        self.close_button.set_sensitive(not busy and bool(self._room))

    def _set_busy(self, text):
        self._busy = text
        self._update_sensitivity()
        self._refresh_status()

    def _tell(self, text):
        # Chamado sempre na main thread (idle_add ou callback de widget).
        self.app.tell(text)

    def set_share(self, link, enabled):
        """Chamado pelo render_share ~20x/s; só atualiza quando o share muda."""
        signature = (link, bool(enabled))
        if signature == self._share_sig:
            return
        self._share_sig = signature
        self._link = link if isinstance(link, str) else ""
        self._share_enabled = bool(enabled)
        self._update_sensitivity()
        self._refresh_status()

    # slow path: keyring/state só em thread
    def _load_initial(self):
        state = None
        state_error = None
        token = None
        email = None
        client_id = None
        try:
            token = soda.resolve_token()
            email = soda.keyring_lookup("email")
            client_id = soda.keyring_lookup("client-id")
        except Exception:
            token = None
        try:
            state = soda.load_room_state()
        except soda.SodaError as error:
            state_error = str(error)
        GLib.idle_add(
            self._apply_initial, token, email, client_id, state, state_error
        )

    def _apply_initial(self, token, email, client_id, state, state_error):
        self._connected = bool(token)
        self._email = email or ""
        self._client_id = client_id or ""
        self._creds_loaded = True
        self._room = state
        self._update_sensitivity()
        self._refresh_status()
        if state_error and hasattr(self.app, "message"):
            self._tell("Soda Arcade: " + state_error)
        return False

    # ---------- login/logout ----------
    def open_login(self):
        if self._busy is not None:
            return
        if self._creds_loaded:
            self._show_login_dialog()
            return
        self._set_busy("Lendo credenciais...")
        threading.Thread(target=self._load_for_login_dialog, daemon=True).start()

    def _load_for_login_dialog(self):
        email = soda.keyring_lookup("email")
        client_id = soda.keyring_lookup("client-id")
        GLib.idle_add(self._open_login_after_prefill, email, client_id)

    def _open_login_after_prefill(self, email, client_id):
        self._email = email or self._email
        self._client_id = client_id or self._client_id
        self._creds_loaded = True
        self._set_busy(None)
        self._show_login_dialog()
        return False

    def _show_login_dialog(self):
        dialog = Gtk.Dialog(
            title="Entrar no Soda Arcade",
            transient_for=self.app.window,
            modal=True,
        )
        dialog.add_buttons(
            "Cancelar", Gtk.ResponseType.CANCEL, "Entrar", Gtk.ResponseType.OK
        )
        dialog.set_default_response(Gtk.ResponseType.OK)
        area = dialog.get_content_area()
        area.set_spacing(8)
        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        entries = {}
        for row, (key, caption, secret) in enumerate(
            (
                ("client_id", "Client id", False),
                ("client_secret", "Client secret", True),
                ("email", "E-mail", False),
                ("password", "Senha", True),
                ("code", "Código 2FA (opcional)", False),
            )
        ):
            label = Gtk.Label(label=caption, xalign=0)
            label.get_style_context().add_class("muted")
            entry = Gtk.Entry()
            entry.set_visibility(not secret)
            entry.set_hexpand(True)
            if key == "client_id":
                entry.set_text(self._client_id)
            elif key == "email":
                entry.set_text(self._email)
            grid.attach(label, 0, row, 1, 1)
            grid.attach(entry, 1, row, 1, 1)
            entries[key] = entry
        area.pack_start(grid, False, False, 0)
        note = Gtk.Label(
            label="A senha e o código 2FA não são salvos; o token fica no keyring.",
            xalign=0,
            wrap=True,
        )
        note.get_style_context().add_class("muted")
        area.pack_start(note, False, False, 0)
        dialog.show_all()
        response = dialog.run()
        values = {key: entry.get_text() for key, entry in entries.items()}
        dialog.destroy()
        if response != Gtk.ResponseType.OK:
            return
        required = ("client_id", "client_secret", "email", "password")
        if any(not values[key].strip() for key in required):
            self._tell("Preencha client id, client secret, e-mail e senha.")
            return
        values["client_id"] = values["client_id"].strip()
        values["email"] = values["email"].strip()
        values["code"] = values["code"].strip()
        self._client_id = values["client_id"]
        self._email = values["email"]
        self._set_busy("Entrando no Soda Arcade...")
        threading.Thread(
            target=self._login_worker, args=(values,), daemon=True
        ).start()

    def _login_worker(self, values):
        secrets = (
            values.get("password"),
            values.get("code"),
            values.get("client_secret"),
            values.get("client_id"),
        )
        try:
            client = soda.SodaClient(
                client_id=values["client_id"],
                client_secret=values["client_secret"],
            )
            result = client.login(
                email=values["email"],
                password=values["password"],
                code=values.get("code", ""),
            )
            soda.keyring_store("token", result.token)
            soda.keyring_store("client-id", values["client_id"])
            soda.keyring_store("client-secret", values["client_secret"])
            soda.keyring_store("email", values["email"])
        except soda.KeyringError as error:
            GLib.idle_add(
                self._login_failed,
                "secret-tool indisponível ou falhou: %s" % error_text(error, secrets),
            )
        except soda.SodaError as error:
            GLib.idle_add(self._login_failed, "Falha no login: " + error_text(error, secrets))
        except Exception as error:  # transporte inesperado não pode matar a thread
            GLib.idle_add(
                self._login_failed, "Falha no login: " + error_text(error, secrets)
            )
        else:
            GLib.idle_add(
                self._login_ok, values["email"], values["client_id"], result.user_name
            )

    def _login_ok(self, email, client_id, user_name):
        self._connected = True
        self._expired = False
        self._email = email
        self._client_id = client_id
        self._set_busy(None)
        suffix = " como %s" % user_name if user_name else ""
        self._tell("Conectado ao Soda Arcade%s." % suffix)
        return False

    def _login_failed(self, text):
        self._set_busy(None)
        self._tell(text)
        return False

    def logout(self):
        if self._busy is not None:
            return
        self._set_busy("Saindo...")
        threading.Thread(target=self._logout_worker, daemon=True).start()

    def _logout_worker(self):
        errors = []
        for key in ("token", "email", "client-id", "client-secret"):
            try:
                soda.keyring_delete(key)
            except Exception as error:
                errors.append(str(error))
        GLib.idle_add(self._logout_done, errors)

    def _logout_done(self, errors):
        env_token = bool(os.environ.get("SODA_TOKEN", "").strip())
        self._connected = env_token
        self._expired = False
        self._email = ""
        self._client_id = ""
        self._set_busy(None)
        if env_token:
            errors.append(
                "SODA_TOKEN ainda está definido no ambiente; remova-o do shell "
                "para sair de fato"
            )
        if errors:
            self._tell("Saiu, mas: " + " | ".join(errors))
        else:
            self._tell("Sessão do Soda Arcade removida do keyring.")
        return False

    # ---------- publicar/encerrar ----------
    def publish(self):
        if self._busy is not None:
            return
        try:
            form = validate_form(
                self.name_entry.get_text(),
                self.game_entry.get_text(),
                self.tags_entry.get_text(),
                self.limit_spin.get_value_as_int(),
                self.desc_entry.get_text(),
            )
        except soda.SodaError as error:
            self._tell(str(error))
            return
        blocker = publish_blocker(self._link, self._share_enabled, self._room)
        if blocker:
            self._tell(blocker)
            return
        self._set_busy("Publicando...")
        threading.Thread(
            target=self._publish_worker,
            args=(self._link, form),
            daemon=True,
        ).start()

    def _publish_worker(self, link, form):
        secrets = []
        try:
            state = soda.load_room_state()
            blocker = publish_blocker(link, True, state)
            if blocker:
                GLib.idle_add(self._publish_failed, blocker)
                return
            token = soda.resolve_token()
            secrets.append(token)
            if not token:
                raise soda.SodaError(
                    "token ausente; entre de novo ou defina SODA_TOKEN"
                )
            client_id, client_secret = soda.resolve_client_credentials()
            secrets.extend((client_secret, client_id))
            if not client_id or not client_secret:
                raise soda.SodaError(
                    "client id/secret ausentes; entre de novo no Soda Arcade"
                )
            share = soda.parse_share_link(link)
            secrets.append(share.secret)
            body = build_v2_from_form(share, form)
            client = soda.SodaClient(
                client_id=client_id, client_secret=client_secret
            )
            room_id, response = client.create_room_v2(
                token=token, body=body, extra_secrets=(share.secret,)
            )
            if room_id is None:
                raise soda.SodaError("resposta sem id de sala", payload=response)
            soda.save_room_state(room_id, form["name"], api="v2")
        except soda.SodaError as error:
            if is_auth_error(error):
                GLib.idle_add(self._auth_expired)
            else:
                text = "Falha ao publicar no Soda (v2): %s" % error_text(
                    error, secrets
                )
                text += (
                    ". O v2 é experimental; tente o v1 pela CLI "
                    "(publish sem --name/--tags) ou publique pelo site."
                )
                GLib.idle_add(self._publish_failed, text)
        except Exception as error:
            GLib.idle_add(
                self._publish_failed,
                "Falha ao publicar no Soda (v2): " + error_text(error, secrets),
            )
        else:
            GLib.idle_add(self._publish_ok, room_id, form["name"])

    def _publish_ok(self, room_id, name):
        self._room = {"api": "v2", "id": room_id, "name": name}
        self._connected = True
        self._expired = False
        self._set_busy(None)
        self._tell(
            "Sala publicada no Soda Arcade: %s (id %s)." % (name, room_id)
        )
        return False

    def _publish_failed(self, text):
        self._set_busy(None)
        self._tell(text)
        return False

    def close(self):
        if self._busy is not None:
            return
        self._set_busy("Encerrando sala...")
        threading.Thread(target=self._close_worker, daemon=True).start()

    def _close_worker(self):
        secrets = []
        state = None
        try:
            state = soda.load_room_state()
            if state is None:
                GLib.idle_add(self._close_missing)
                return
            token = soda.resolve_token()
            secrets.append(token)
            if not token:
                raise soda.SodaError(
                    "token ausente; entre de novo ou defina SODA_TOKEN"
                )
            client_id, client_secret = soda.resolve_client_credentials()
            secrets.extend((client_secret, client_id))
            if not client_id or not client_secret:
                raise soda.SodaError(
                    "client id/secret ausentes; entre de novo no Soda Arcade"
                )
            client = soda.SodaClient(
                client_id=client_id, client_secret=client_secret
            )
            if state["api"] == "v2":
                client.delete_room_v2(token=token, room_id=state["id"])
            else:
                client.close_room(token=token)
            try:
                soda.remove_room_state()
            except soda.SodaError as error:
                raise soda.SodaError(
                    "sala fechada, mas o state não foi removido: %s" % error
                ) from None
        except soda.SodaError as error:
            if is_auth_error(error):
                GLib.idle_add(self._auth_expired)
            else:
                GLib.idle_add(
                    self._close_failed,
                    "Falha ao encerrar no Soda: " + error_text(error, secrets),
                )
        except Exception as error:
            GLib.idle_add(
                self._close_failed,
                "Falha ao encerrar no Soda: " + error_text(error, secrets),
            )
        else:
            GLib.idle_add(self._close_ok, state)

    def _close_ok(self, state):
        self._room = None
        self._set_busy(None)
        self._tell(
            "Sala %s encerrada no Soda Arcade; host e compartilhamento "
            "continuam ligados." % state.get("id", "?")
        )
        return False

    def _close_missing(self):
        # O state pode ter sido removido pelo CLI; limpa o cache do card.
        self._room = None
        self._set_busy(None)
        self._tell("Nenhuma sala publicada para encerrar.")
        return False

    def _close_failed(self, text):
        self._set_busy(None)
        self._tell(text)
        return False

    def _auth_expired(self):
        self._expired = True
        self._set_busy(None)
        self._tell("Sessão expirada; entre de novo. O token não foi apagado.")
        return False
