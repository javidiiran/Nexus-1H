#!/usr/bin/env python3
"""Scanner 5.1 single-engine Telegram controls and continuous scan/report scheduler."""
from __future__ import annotations
import json, logging, os, queue, signal, subprocess, sys, threading, time, tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import requests

ROOT=Path(__file__).resolve().parent
CONTROL=ROOT/"scan_control.json"
STATE=ROOT/"state.json"
DAILY_STATE=ROOT/"daily_report_state.json"
KEY="scanner51_v1"
SCANNER=ROOT/"scanner.py"
LOG=logging.getLogger("scanner51-continuous")
SESSION_MINUTES=340
SCAN_INTERVAL_SECONDS=15
STATE_PERSIST_INTERVAL_SECONDS=300
_LAST_STATE_PUSH_AT=0.0
_LAST_BASKET_SIGNATURE=None
TEHRAN=ZoneInfo("Asia/Tehran")
HEARTBEAT_INTERVAL_SECONDS=60


class RuntimeHeartbeat:
    """Publish runner liveness to a dedicated GitHub issue without touching scanner state."""
    def __init__(self):
        self.token=os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN","")
        self.repo=os.getenv("GITHUB_REPOSITORY","")
        self.issue=os.getenv("GITHUB_ISSUE_NUMBER","")
        self.run_id=os.getenv("GITHUB_RUN_ID","")
        self.run_attempt=os.getenv("GITHUB_RUN_ATTEMPT","")
        self.lock=threading.Lock()
        self.stop_event=threading.Event()
        self.fields={"status":"starting","scan_process":"not_started","scan_pid":None,
                     "scan_started_epoch":None,"session_started_epoch":int(time.time()),"last_cycle_exit":None}
        self.thread=None
        self.last_success_epoch=None

    def update(self, **fields):
        with self.lock:
            self.fields.update(fields)

    def publish(self):
        if not (self.token and self.repo and self.issue and self.run_id):
            LOG.error("Runtime heartbeat disabled: GitHub token/repository/issue/run metadata missing")
            return False
        with self.lock:
            payload=dict(self.fields)
        now=time.time()
        payload.update({
            "service":"scanner51",
            "run_id":self.run_id,
            "run_attempt":self.run_attempt,
            "heartbeat_epoch":int(now),
            "heartbeat_at":datetime.now(timezone.utc).isoformat(),
        })
        try:
            response=requests.patch(
                f"https://api.github.com/repos/{self.repo}/issues/{self.issue}",
                headers={"Authorization":f"Bearer {self.token}",
                         "Accept":"application/vnd.github+json",
                         "X-GitHub-Api-Version":"2022-11-28"},
                json={"body":json.dumps(payload,ensure_ascii=False,indent=2)},
                timeout=20,
            )
            response.raise_for_status()
            self.last_success_epoch=int(now)
            return True
        except Exception:
            LOG.exception("Runtime heartbeat publish failed")
            return False

    def loop(self):
        while not self.stop_event.is_set():
            self.publish()
            self.stop_event.wait(HEARTBEAT_INTERVAL_SECONDS)

    def start(self):
        self.publish()
        self.thread=threading.Thread(target=self.loop,name="scanner5-heartbeat",daemon=True)
        self.thread.start()

    def close(self):
        self.update(status="stopping")
        self.publish()
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)




def read_control():
    try:
        data=json.loads(CONTROL.read_text())
        return data if isinstance(data,dict) else {"scan_enabled":True}
    except Exception:
        return {"scan_enabled":True}


def write_control(data):
    tmp=CONTROL.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")
    tmp.replace(CONTROL)


def _basket_detail_lines(symbol, cache):
    """Return one-line multi-period price changes and six independent TR dots."""
    if symbol in cache:
        return cache[symbol]
    from scanner import fetch_candles, calculate_technical_rating

    def pct(closes, bars):
        if len(closes) <= bars or not closes[-1-bars]:
            return "N/A"
        value = (closes[-1] / closes[-1-bars] - 1.0) * 100.0
        return f"{value:+.2f}%"

    try:
        hourly = fetch_candles(symbol, "1h")
        closes = [float(c.close) for c in hourly]
        changes = (
            f"هفتگی {pct(closes,168)} | روزانه {pct(closes,24)} | "
            f"۶ساعته {pct(closes,6)} | ساعتی {pct(closes,1)}"
        )
    except Exception as exc:
        LOG.warning("Basket price changes unavailable for %s: %s", symbol, exc)
        changes = "هفتگی N/A | روزانه N/A | ۶ساعته N/A | ساعتی N/A"

    timeframes = ("5m", "15m", "30m", "1h", "4h", "1d")
    icons = {"BUY": "🟢", "SELL": "🔴", "NEUTRAL": "⚪", "N/A": "⚪"}
    ratings = []
    for timeframe in timeframes:
        try:
            candles = fetch_candles(symbol, timeframe)
            rating = calculate_technical_rating(candles) if len(candles) >= 260 else "N/A"
        except Exception as exc:
            LOG.warning("Basket Technical Rating unavailable for %s %s: %s", symbol, timeframe, exc)
            rating = "N/A"
        ratings.append(f"{timeframe} {icons.get(rating, '⚪')}")
    result = (changes, "Technical Rating: " + " | ".join(ratings))
    cache[symbol] = result
    return result


class TelegramControl:
    def __init__(self):
        self.token=os.getenv("TELEGRAM_BOT_TOKEN","").strip()
        self.chat=str(os.getenv("TELEGRAM_CHAT_ID","")).strip()
        self.base=f"https://api.telegram.org/bot{self.token}"
        self.enabled=bool(read_control().get("scan_enabled",True))
        self.offset=0
        self.stop=threading.Event()
        self.manual=threading.Event()
        self.manual_requests=queue.Queue()
        self.status=threading.Event()
        self.status.set()
        self.state_dirty=threading.Event()
        self.thread=None

    def api(self,method,params=None,files=None):
        response=requests.post(f"{self.base}/{method}",data=params or {},files=files,timeout=90 if files else 35)
        response.raise_for_status()
        payload=response.json()
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram {method} returned ok=false")
        return payload

    def alert(self,message):
        """Send a best-effort Telegram warning without interrupting scan recovery."""
        if not self.token or not self.chat:
            LOG.error("Telegram alert unavailable: credentials are missing; alert=%s",message)
            return False
        try:
            self.api("sendMessage",{"chat_id":self.chat,"text":message})
            return True
        except Exception:
            LOG.exception("Telegram scan-failure alert could not be delivered")
            return False

    def panel(self):
        keyboard={"inline_keyboard":[
            [{"text":"▶ START SCANNER 5.1","callback_data":"s5_start"},{"text":"■ STOP SCANNER 5.1","callback_data":"s5_stop"}],
            [{"text":"🔄 REFRESH — CLEAN ALL ACTIONS & RESTART","callback_data":"s5_refresh"}],
            [{"text":"📋 MANUAL REPORT","callback_data":"s5_manual:1"}],
            [{"text":"📚 SHOW BUY + SELL DIRECTIONAL BASKETS","callback_data":"s5_baskets"}],
            [{"text":"📈 SHOW 6H MOVERS — BUY + SELL","callback_data":"s5_movers"}],
            [{"text":"📅 SHOW 24H MOVERS — BUY + SELL","callback_data":"s5_daily_movers"}],
            [{"text":"📊 SHOW 6H ADX+ER — BUY + SELL","callback_data":"s5_adxer"}],
            [{"text":"🗑 CLEAR ALL SIGNALS","callback_data":"s5_clear"}]]}
        self.api("sendMessage",{"chat_id":self.chat,
            "text":f"Scanner 5.1 control panel — scan status: {'ENABLED' if self.enabled else 'DISABLED'}",
            "reply_markup":json.dumps(keyboard,ensure_ascii=False)})


    def clear_history(self):
        """Clear all registered signal history for both motors, without changing scanner operation."""
        from scanner import update_state_document
        now_ms = int(time.time() * 1000)
        count_box = {"count": 0}

        def clear_list(items):
            if not isinstance(items, list):
                return []
            count_box["count"] += sum(1 for item in items if isinstance(item, dict))
            return []

        def mutate(state):
            engines = state.get("engines", {})
            if not isinstance(engines, dict):
                engines = {}
            for engine_id in ("1",):
                engine_state = engines.get(engine_id, {})
                if not isinstance(engine_state, dict):
                    engine_state = {}
                engine_state["daily_signal_history"] = clear_list(
                    engine_state.get("daily_signal_history", [])
                )
                count_box["count"] += sum(1 for item in engine_state.get("pending_signal_report", []) if isinstance(item, dict))
                engine_state.pop("pending_signal_report", None)
                engine_state["signal_history_cleared_at_ms"] = now_ms
                # Keep emitted_cross_keys: this button clears history, not signal deduplication.
                engines[engine_id] = engine_state
            state["engines"] = engines
            state["daily_signal_history"] = clear_list(state.get("daily_signal_history", []))
            count_box["count"] += sum(1 for item in state.get("pending_signal_report", []) if isinstance(item, dict))
            state.pop("pending_signal_report", None)
            state["signal_history_cleared_at_ms"] = now_ms
            return state

        update_state_document(mutate)
        self.state_dirty.set()
        self.api("sendMessage", {"chat_id": self.chat,
            "text": f"تمام سیگنال‌های ثبت‌شده و در انتظار ارسال Scanner 5.1 پاک شدند: {count_box['count']} مورد. کلیدهای جلوگیری از تکرار، سبدهای مشترک و منطق فیلترها حفظ شدند."})

    def handle(self,update):
        callback=update.get("callback_query") or {}
        message=callback.get("message") or {}
        if str((message.get("chat") or {}).get("id"))!=self.chat:
            return
        action=callback.get("data","")
        if action.startswith("s5_remove:"):
            # Callback identity is scoped to one basket and one direction:
            # s5_remove:<source>:<direction>:<symbol>
            parts=action.split(":",3)
            if len(parts)==4:
                _,basket_source,direction,symbol=parts
                basket_source=basket_source.strip().upper()
                direction=direction.strip().upper()
                symbol=symbol.strip().upper()
                if (basket_source in ("6H_MOVERS","6H_ADX_ER","24H_MOVERS")
                        and direction in ("BUY","SELL") and symbol):
                    from scanner import update_state_document
                    from scanner5_engine import remove_from_basket
                    update_state_document(
                        lambda state: remove_from_basket(
                            state,symbol,basket_source,direction
                        )
                    )
                    self.state_dirty.set()
                    self.api("sendMessage",{"chat_id":self.chat,
                        "text":f"{symbol} از سبد مشترک موتور واحد در جهت {direction} حذف شد؛ رتبه بعدی همان سبد و همان جهت جایگزین می‌شود. سبد دیگر و جهت مخالف تغییر نمی‌کنند."})
        elif action=="s5_start":
            was_enabled=self.enabled
            self.enabled=True
            write_control({"scan_enabled":True})
            self.state_dirty.set()
            if not was_enabled:
                self.status.set()
                response="موتور واحد Scanner 5.1 فعال شد؛ گزارش وضعیت در چرخه بعدی ارسال می‌شود."
            else:
                response="Scanner 5.1 از قبل فعال است؛ گزارش شروع تکراری ارسال نمی‌شود."
            self.api("sendMessage",{"chat_id":self.chat,"text":response})
        elif action=="s5_stop":
            self.enabled=False
            write_control({"scan_enabled":False})
            self.state_dirty.set()
            self.api("sendMessage",{"chat_id":self.chat,"text":"دستور توقف Scanner 5.1 اعمال شد؛ چرخه اسکن متوقف می‌شود."})
        elif action=="s5_refresh":
            token=os.getenv("GH_TOKEN","").strip()
            repository=os.getenv("GITHUB_REPOSITORY","").strip()
            if not token or not repository:
                self.api("sendMessage",{"chat_id":self.chat,
                    "text":"❌ رفرش پاک‌سازی اجرا نشد: دسترسی GitHub Actions در این اجرای اسکنر موجود نیست."})
            else:
                response=requests.post(
                    f"https://api.github.com/repos/{repository}/dispatches",
                    headers={"Authorization":f"Bearer {token}","Accept":"application/vnd.github+json",
                             "X-GitHub-Api-Version":"2022-11-28"},
                    json={"event_type":"scanner51_refresh"},
                    timeout=30)
                response.raise_for_status()
                self.api("sendMessage",{"chat_id":self.chat,
                    "text":"🔄 درخواست رفرش به نگهبان رسید. نگهبان اجراهای قدیمی و صف‌شده را لغو و سوابق اجرای آن‌ها را پاک می‌کند؛ سپس فقط یک اجرای تازه Scanner 5.1 را شروع می‌کند. گزارش‌ها و داده‌های اسکن حفظ می‌شوند."})
        elif action=="s5_manual:1":
            self.manual_requests.put(1)
            self.manual.set()
            self.api("sendMessage",{"chat_id":self.chat,"text":"گزارش دستی Scanner 5.1 در صف قرار گرفت."})
        elif action in ("s5_baskets","s5_movers","s5_adxer","s5_daily_movers"):
            from scanner import read_state_document
            document=read_state_document()
            state=document.get(KEY,{}) if isinstance(document,dict) else {}
            snapshot=state.get("last_baskets",{}) if isinstance(state,dict) else {}
            directions=snapshot.get("directions",{}) if isinstance(snapshot,dict) else {}
            if (not state.get("basket_ready",False)
                    or not isinstance(directions,dict) or not directions):
                self.api("sendMessage",{"chat_id":self.chat,
                    "text":"هنوز سه سبد اولیه کامل و دو سبد نهایی BUY و SELL آماده نیستند؛ تا تکمیل داده‌ها اسکن آغاز نمی‌شود."})
            else:
                refresh_ms=int(snapshot.get("refresh_bucket_start_ms",0) or 0)
                refresh_text=(datetime.fromtimestamp(refresh_ms/1000,tz=timezone.utc)
                              .astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M:%S")
                              if refresh_ms else "نامشخص")
                if action=="s5_baskets":
                    scan_baskets=state.get("directional_scan_baskets",{})
                    if isinstance(scan_baskets,dict):
                        for scan_direction in ("BUY","SELL"):
                            members=scan_baskets.get(scan_direction,[])
                            members=members if isinstance(members,list) else []
                            icon="🟢" if scan_direction=="BUY" else "🔴"
                            lines=[
                                f"━━ سبد نهایی اسکن {scan_direction} {icon} ━━",
                                "هر نماد فقط یک‌بار در این جهت ثبت می‌شود؛ منشأ همه عضویت‌ها حفظ شده است.",
                                f"تعداد نماد یکتا: {len(members)}",
                            ]
                            for position,member in enumerate(members,1):
                                if not isinstance(member,dict): continue
                                symbol=str(member.get("symbol","N/A")).upper()
                                origins=" + ".join(member.get("basket_sources",[]) or [])
                                lines.append(f"{position}. {symbol} | {origins or 'منشأ نامشخص'}")
                            if not members:
                                lines.append("هنوز سبد نهایی آماده نشده است.")
                            self.api("sendMessage",{"chat_id":self.chat,"text":"\n".join(lines)})
                groups=(
                    ("movers","سبد رشد/افت شش‌ساعته","مرتب‌سازی: BUY از بیشترین رشد، SELL از بیشترین افت"),
                    ("daily_movers","سبد رشد/افت روزانه ۲۴ساعته","مرتب‌سازی: BUY از بیشترین رشد روزانه، SELL از بیشترین افت روزانه"),
                    ("adx_er","سبد ADX+ER شش‌ساعته","مرتب‌سازی: امتیاز ADX × |ER| از بیشترین به کمترین"),
                )
                selected_groups=tuple(
                    group for group in groups
                    if action=="s5_baskets"
                    or (action=="s5_movers" and group[0]=="movers")
                    or (action=="s5_daily_movers" and group[0]=="daily_movers")
                    or (action=="s5_adxer" and group[0]=="adx_er")
                )
                detail_cache={}
                for direction in ("BUY","SELL"):
                    side=directions.get(direction,{})
                    if not isinstance(side,dict): side={}
                    for key,title,sort_note in selected_groups:
                        rows=side.get(key,[])
                        rows=rows if isinstance(rows,list) else []
                        direction_icon="🟢" if direction=="BUY" else "🔴"
                        lines=[
                            f"━━ {title} | {direction_icon} {direction} ━━",
                            f"زمان آخرین نوسازی UTC: {refresh_text}",
                            "رتبه‌ها به ترتیب سبد هستند؛ هر ارز از خط جدید آغاز می‌شود.",
                            sort_note,
                            f"تعداد: {len(rows)}",
                            "تغییر قیمت: هفتگی | روزانه | ۶ساعته | ساعتی",
                            "TR مستقل: 5m | 15m | 30m | 1h | 4h | 1d",
                            "",
                        ]
                        keyboard=[]
                        for position,row in enumerate(rows,1):
                            if not isinstance(row,dict): continue
                            symbol=str(row.get("symbol","N/A")).upper()
                            adx=row.get("adx")
                            er=row.get("er")
                            score=row.get("adx_er_score")
                            pdi=row.get("plus_di")
                            mdi=row.get("minus_di")
                            adx_text=f"{float(adx):.1f}" if adx is not None else "N/A"
                            er_text=f"{float(er):+.3f}" if er is not None else "N/A"
                            score_text=f"{float(score):.2f}" if score is not None else "N/A"
                            di_text=f"{float(pdi):.1f}/{float(mdi):.1f}" if pdi is not None and mdi is not None else "N/A"
                            rank=int(row.get("rank",position) or position)
                            changes,rating_line=_basket_detail_lines(symbol,detail_cache)
                            lines.append(f"{rank}. {symbol} {direction_icon} {direction}")
                            lines.append(f"   {changes}")
                            lines.append(f"   {rating_line}")
                            if key=="daily_movers":
                                daily_change=row.get("daily_change")
                                daily_text=f"{float(daily_change):+.2f}%" if daily_change is not None else "N/A"
                                lines.append(f"   تغییر ۲۴ساعته: {daily_text}")
                            if key=="adx_er":
                                lines.append(f"   ADX {adx_text} | ER {er_text} | امتیاز {score_text} | +DI/-DI {di_text}")
                            lines.append("")
                            source_id={"movers":"6H_MOVERS","adx_er":"6H_ADX_ER",
                                       "daily_movers":"24H_MOVERS"}[key]
                            keyboard.append([{"text":f"✖ حذف {symbol} از سبد {direction}",
                                              "callback_data":f"s5_remove:{source_id}:{direction}:{symbol}"}])
                        if not rows:
                            lines.append("در این سبد ارزی واجد شرایط وجود ندارد.")
                        payload={"chat_id":self.chat,"text":"\n".join(lines)}
                        if keyboard:
                            payload["reply_markup"]=json.dumps({"inline_keyboard":keyboard},ensure_ascii=False)
                        self.api("sendMessage",payload)
        elif action=="s5_clear":
            self.clear_history()
        if callback.get("id"):
            try:self.api("answerCallbackQuery",{"callback_query_id":callback["id"]})
            except Exception:pass

    def poll(self):
        if not self.token or not self.chat:
            return
        try:
            response=requests.get(f"{self.base}/getUpdates",
                params={"offset":self.offset,"timeout":20,
                        "allowed_updates":json.dumps(["callback_query"])},timeout=30)
            response.raise_for_status()
            for update in response.json().get("result",[]):
                self.offset=max(self.offset,int(update.get("update_id",0))+1)
                self.handle(update)
        except Exception as exc:
            LOG.warning("Telegram polling: %s",exc)

    def loop(self):
        while not self.stop.is_set():
            self.poll()

    def start(self):
        if not self.token or not self.chat:
            LOG.warning("Telegram credentials are missing; control panel is disabled")
            return
        self.thread=threading.Thread(target=self.loop,daemon=True)
        self.thread.start()
        for attempt in range(5):
            try:
                self.panel()
                return
            except Exception as exc:
                LOG.warning("Control panel delivery attempt %d/5 failed: %s",attempt+1,exc)
                if attempt<4:time.sleep(5)
        LOG.error("Scanner 5 control panel could not be delivered after five attempts")


def daily_report_sent(day):
    try:
        data=json.loads(DAILY_STATE.read_text())
        return data.get("last_auto_daily_report")==day
    except Exception:
        return False


def due_daily(now=None):
    now=now or datetime.now(TEHRAN)
    day=now.date().isoformat()
    return now.hour==23 and now.minute>=50 and not daily_report_sent(day)


def mark_daily(day=None):
    day=day or datetime.now(TEHRAN).date().isoformat()
    try:
        data=json.loads(DAILY_STATE.read_text())
        if not isinstance(data,dict):data={}
    except Exception:
        data={}
    data["last_auto_daily_report"]=day
    tmp=DAILY_STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")
    tmp.replace(DAILY_STATE)


def _basket_signature():
    try:
        from scanner import read_state_document
        data=read_state_document()
        state=data.get(KEY,{}) if isinstance(data,dict) else {}
        entries=state.get("basket_entries",{}) if isinstance(state,dict) else {}
        return tuple(sorted((str(symbol),int(value.get("entered_at_ms",0)),str(value.get("direction","")))
                            for symbol,value in entries.items() if isinstance(value,dict)))
    except Exception:
        return ()


def persist_runtime_state(force=False):
    """Persist runtime state and retry any previously committed but unpushed state."""
    global _LAST_STATE_PUSH_AT, _LAST_BASKET_SIGNATURE
    if os.getenv("GITHUB_ACTIONS","").lower()!="true":
        return
    try:
        basket_signature=_basket_signature()
        basket_changed=basket_signature!=_LAST_BASKET_SIGNATURE
        state_dirty=subprocess.run(["git","diff","--quiet","--","state.json"],
            cwd=ROOT,check=False).returncode!=0
        control_dirty=subprocess.run(["git","diff","--quiet","--","scan_control.json"],
            cwd=ROOT,check=False).returncode!=0
        daily_dirty=subprocess.run(["git","diff","--quiet","--","daily_report_state.json"],
            cwd=ROOT,check=False).returncode!=0
        archive_status=subprocess.run(["git","status","--porcelain","--","reports"],
            cwd=ROOT,check=True,capture_output=True,text=True)
        archive_dirty=bool(archive_status.stdout.strip())

        # A failed push/rebase leaves a local commit while the working tree is
        # clean. Detect that commit explicitly so the next cycle retries it.
        ahead_check=subprocess.run(["git","rev-list","--count","origin/main..HEAD"],
            cwd=ROOT,check=False,capture_output=True,text=True)
        if ahead_check.returncode!=0:
            subprocess.run(["git","fetch","origin","main"],cwd=ROOT,check=True,timeout=60)
            ahead_check=subprocess.run(["git","rev-list","--count","origin/main..HEAD"],
                cwd=ROOT,check=True,capture_output=True,text=True)
        has_unpushed=int(ahead_check.stdout.strip() or "0")>0

        if not force and not state_dirty and not control_dirty and not daily_dirty and not archive_dirty and not has_unpushed:
            return
        if (not force and state_dirty and not control_dirty and not daily_dirty
                and not archive_dirty and not basket_changed and not has_unpushed
                and time.monotonic()-_LAST_STATE_PUSH_AT<STATE_PERSIST_INTERVAL_SECONDS):
            return

        subprocess.run(["git","config","user.name","github-actions[bot]"],cwd=ROOT,check=True)
        subprocess.run(["git","config","user.email","41898282+github-actions[bot]@users.noreply.github.com"],cwd=ROOT,check=True)
        add_paths=["state.json","scan_control.json","daily_report_state.json"]
        if (ROOT/"reports").exists():
            add_paths.append("reports")
        subprocess.run(["git","add",*add_paths],cwd=ROOT,check=True)
        staged=subprocess.run(["git","diff","--cached","--quiet"],cwd=ROOT,check=False)
        if staged.returncode!=0:
            subprocess.run(["git","commit","-m","Persist Scanner 5.1 runtime state"],cwd=ROOT,check=True,timeout=60)

        subprocess.run(["git","fetch","origin","main"],cwd=ROOT,check=True,timeout=60)
        rebase=subprocess.run(["git","rebase","origin/main"],cwd=ROOT,check=False,timeout=120)
        if rebase.returncode:
            subprocess.run(["git","rebase","--abort"],cwd=ROOT,check=False)
            LOG.error("Scanner 5.1 state rebase failed; pending local commit retained for retry")
            return

        ahead_check=subprocess.run(["git","rev-list","--count","origin/main..HEAD"],
            cwd=ROOT,check=True,capture_output=True,text=True)
        if int(ahead_check.stdout.strip() or "0")>0:
            pushed=subprocess.run(["git","push","origin","HEAD:main"],cwd=ROOT,check=False,timeout=120)
            if pushed.returncode:
                LOG.error("Scanner 5 runtime state push failed; next cycle will retry the unpushed commit")
                return
            subprocess.run(["git","fetch","origin","main"],cwd=ROOT,check=True,timeout=60)
        _LAST_STATE_PUSH_AT=time.monotonic()
        _LAST_BASKET_SIGNATURE=basket_signature
    except Exception:
        LOG.exception("Scanner 5 state persistence failed; pending changes will be retried")

def _launch(args):
    return subprocess.Popen([sys.executable,"-u",str(SCANNER)]+args,cwd=ROOT)


def _stop_process(process,label):
    if process is None or process.poll() is not None:
        return
    LOG.info("Stopping %s process",label)
    process.terminate()
    try:process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def run_session():
    control=TelegramControl()
    heartbeat=RuntimeHeartbeat()
    heartbeat.start()
    previous_sigterm=signal.getsignal(signal.SIGTERM)
    previous_sigint=signal.getsignal(signal.SIGINT)
    def request_shutdown(signum, frame):
        LOG.warning("Received shutdown signal %s; stopping Scanner 5 cleanly",signum)
        control.stop.set()
    signal.signal(signal.SIGTERM,request_shutdown)
    signal.signal(signal.SIGINT,request_shutdown)
    control.start()
    heartbeat.update(status="running" if control.enabled else "disabled_by_control")
    deadline=time.monotonic()+SESSION_MINUTES*60
    scan_process=None
    manual_processes={}
    manual_pending=set()
    daily_process=None
    daily_process_day=None
    daily_retry_after=0.0
    scan_retry_after=0.0
    try:
        while time.monotonic()<deadline and not control.stop.is_set():
            if control.state_dirty.is_set():
                control.state_dirty.clear()
                persist_runtime_state(force=True)

            if control.manual.is_set():
                control.manual.clear()
                while True:
                    try:
                        manual_pending.add(int(control.manual_requests.get_nowait()))
                    except queue.Empty:
                        break
            for requested_engine in sorted(tuple(manual_pending)):
                active=manual_processes.get(requested_engine)
                if active is None or active.poll() is not None:
                    manual_processes[requested_engine]=_launch(
                        ["--manual-report","--manual-engine",str(requested_engine)]
                    )
                    manual_pending.discard(requested_engine)
                    LOG.info("Independent manual report for motor %s started",requested_engine)

            now=datetime.now(TEHRAN)
            today=now.date().isoformat()
            if daily_process is None and time.monotonic()>=daily_retry_after and due_daily(now):
                daily_process_day=today
                daily_process=_launch(["--daily-report"])
                LOG.info("Scanner 5.1 23:50 Tehran daily aggregate report started for %s",today)

            for completed_engine,process in list(manual_processes.items()):
                if process.poll() is not None:
                    LOG.info("Manual report for motor %s finished with exit code %s",
                             completed_engine,process.returncode)
                    persist_runtime_state(force=True)
                    manual_processes.pop(completed_engine,None)

            if daily_process is not None and daily_process.poll() is not None:
                code=daily_process.returncode
                LOG.info("Scanner 5.1 23:50 daily aggregate finished with exit code %s",code)
                if code==0:
                    mark_daily(daily_process_day)
                    persist_runtime_state(force=True)
                    daily_retry_after=0.0
                else:
                    daily_retry_after=time.monotonic()+60
                    LOG.error("Daily report failed; retrying in 60 seconds")
                daily_process=None
                daily_process_day=None

            if control.enabled and scan_process is None and time.monotonic()>=scan_retry_after:
                args=["--status-report"] if control.status.is_set() else []
                if args:control.status.clear()
                scan_process=_launch(args)
                heartbeat.update(status="running",scan_process="running",scan_pid=scan_process.pid,
                                 scan_started_epoch=int(time.time()),scan_mode="status" if args else "automatic",
                                  last_cycle_exit=None)
                LOG.info("Market scan cycle started%s", " with status report" if args else "")
            elif not control.enabled and scan_process is not None:
                _stop_process(scan_process,"market scan")
                scan_process=None
                heartbeat.update(status="disabled_by_control",scan_process="stopped",scan_pid=None)
                persist_runtime_state(force=True)

            if scan_process is not None and scan_process.poll() is not None:
                code=scan_process.returncode
                LOG.info("Market scan cycle finished with exit code %s",code)
                scan_process=None
                heartbeat.update(scan_process="idle",scan_pid=None,last_cycle_exit=code,
                                 last_cycle_finished_epoch=int(time.time()))
                if code!=0:
                    control.status.set()
                    scan_retry_after=time.monotonic()+30
                    LOG.error("Scan cycle failed; retrying with a status report in 30 seconds")
                    run_url=f"{os.getenv('GITHUB_SERVER_URL','https://github.com')}/{os.getenv('GITHUB_REPOSITORY','')}/actions/runs/{os.getenv('GITHUB_RUN_ID','')}"
                    control.alert("🚨 Scanner 5.1: چرخه اسکن با خطا متوقف شد (exit code: %s). تلاش مجدد با گزارش وضعیت تا ۳۰ ثانیه دیگر انجام می‌شود.\n%s" % (code,run_url))
                else:
                    scan_retry_after=time.monotonic()+SCAN_INTERVAL_SECONDS
                persist_runtime_state(force=False)

            time.sleep(1)

        return 0
    finally:
        _stop_process(scan_process,"market scan")
        for completed_engine,process in list(manual_processes.items()):
            _stop_process(process,f"manual report {completed_engine}")
        _stop_process(daily_process,"daily report")
        control.stop.set()
        if control.thread:
            control.thread.join(timeout=3)
        persist_runtime_state(force=True)
        heartbeat.update(status="session_ended",scan_process="stopped",scan_pid=None)
        heartbeat.close()
        signal.signal(signal.SIGTERM,previous_sigterm)
        signal.signal(signal.SIGINT,previous_sigint)


if __name__=="__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"),
        format="%(asctime)s %(levelname)s %(message)s")
    raise SystemExit(run_session())
