"""Drives the real UI in headless Chromium (pip install playwright && playwright install chromium). Screenshots go to tests/screenshots."""
import os, sys, re, time, json, subprocess, tempfile, shutil, urllib.request
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT+"/tests"); sys.path.insert(0, ROOT)
import origin
from playwright.sync_api import sync_playwright
SHOTS=os.path.join(ROOT,"tests","screenshots"); os.makedirs(SHOTS,exist_ok=True)
org=origin.start(); O="http://127.0.0.1:%d"%org.server_address[1]
tmp=tempfile.mkdtemp(); dl=tmp+"/dl"; os.makedirs(dl)
env=dict(os.environ,CDM_DATA_DIR=tmp+"/data",CDM_BACKOFF_SCALE="0.05")
p=subprocess.Popen([sys.executable,ROOT+"/server.py","--parent-pid",str(os.getpid())],stdout=subprocess.PIPE,env=env,text=True)
port=int(re.match(r"CDM_READY (\d+)",p.stdout.readline()).group(1)); B="http://127.0.0.1:%d"%port
tok=re.search(r'name="cdm-token" content="([^"]+)"',urllib.request.urlopen(B+"/").read().decode()).group(1)
def api(path,body=None,origin_hdr=None,token=tok):
    h={"Content-Type":"application/json"}
    if token: h["X-CDM-Token"]=token
    if origin_hdr: h["Origin"]=origin_hdr
    r=urllib.request.Request(B+path,data=json.dumps(body).encode() if body is not None else None,headers=h)
    return json.loads(urllib.request.urlopen(r).read())
api("/api/settings",{"downloadDir":dl})
problems=[]; ok=[]
def check(name,cond,extra=""):
    (ok if cond else problems).append(name+(" :: "+str(extra) if (extra and not cond) else ""))
try:
  with sync_playwright() as pw:
    br=pw.chromium.launch(); ctx=br.new_context(viewport={"width":1280,"height":760},color_scheme="dark"); pg=ctx.new_page()
    errs=[]; pg.on("console",lambda m: errs.append(m.text) if m.type=="error" else None); pg.on("pageerror",lambda e: errs.append("PAGEERROR "+str(e)))
    pg.goto(B+"/"); pg.wait_for_selector(".app")
    check("renders without Babel / console errors", not errs, errs)
    check("empty state", pg.locator(".empty").first.is_visible())
    empty_metrics = pg.evaluate("(()=>{const t=document.querySelector('.table-wrap');return {sh:t.scrollHeight,ch:t.clientHeight,sb:t.offsetWidth-t.clientWidth}})()")
    check("empty state has no vertical scrollbar", empty_metrics["sh"] <= empty_metrics["ch"] and empty_metrics["sb"] == 0, empty_metrics)
    pg.screenshot(path=SHOTS+"/01_empty.png")
    # add one download through the dialog
    pg.keyboard.press("Control+n"); pg.wait_for_selector("[role=dialog]")
    pg.fill("#urls", O+"/range/movie.mp4?d=200")
    check("link validation text", "1 link ready" in pg.inner_text(".modal"))
    pg.screenshot(path=SHOTS+"/02_add.png")
    pg.click("text=Start"); pg.wait_for_selector(".row")
    pg.wait_for_selector(".badge.Downloading", timeout=5000)
    pg.click(".row .t"); time.sleep(1.2)
    pg.screenshot(path=SHOTS+"/03_downloading.png")
    check("detail panel shows segments", pg.locator(".segmap .seg").count()>=2, pg.locator(".segmap .seg").count())
    # pause / resume with toolbar + keyboard
    pg.click("button:has-text('Pause')"); time.sleep(0.9)
    check("paused via toolbar", pg.locator(".row .badge").first.inner_text()=="Paused", pg.locator(".row .badge").first.inner_text())
    pg.keyboard.press("Space"); time.sleep(1.0)
    check("resumed via Space", pg.locator(".row .badge").first.inner_text()=="Downloading", pg.locator(".row .badge").first.inner_text())
    pg.wait_for_selector(".badge.Completed", timeout=30000)
    check("file on disk", os.path.exists(dl+"/movie.mp4") and os.path.getsize(dl+"/movie.mp4")==origin.SIZE)
    # batch with pattern, queued
    pg.keyboard.press("Control+b"); pg.wait_for_selector("#urls")
    pg.fill("#urls", O+"/small/pic[01-05].jpg\nnot a url")
    t=pg.inner_text(".modal"); check("pattern expanded to 5 + invalid line flagged", "5 links ready" in t and "1 line ignored" in t, t[:300])
    pg.click("text=Download later"); time.sleep(1.0)
    check("5 waiting rows", pg.locator(".row .badge:has-text('Waiting')").count()==5, pg.locator(".row .badge").all_inner_texts())
    # queues modal: start queue
    pg.click("button:has-text('Queues')"); pg.wait_for_selector("text=Queues & schedule")
    pg.click(".card input[type=checkbox] >> nth=0"); pg.wait_for_selector("input[type=time]")
    check("schedule fields appear", pg.locator("input[type=time]").count()==2)
    pg.screenshot(path=SHOTS+"/04_queues.png")
    pg.click(".card button:has-text('Start')"); pg.keyboard.press("Escape"); time.sleep(0.4)
    pg.wait_for_function("document.querySelectorAll('.badge.Completed').length>=6", timeout=30000)
    check("queue ran all 5", True)
    # error row
    pg.keyboard.press("Control+n"); pg.fill("#urls", O+"/status/404/missing.zip"); pg.click("text=Start"); 
    pg.wait_for_selector(".badge.Error", timeout=15000); pg.screenshot(path=SHOTS+"/05_mixed.png")
    check("error text visible", "404" in pg.locator(".row .s.err").first.inner_text())
    # context menu
    pg.locator(".row").first.click(button="right"); pg.wait_for_selector(".ctx")
    labels=pg.locator(".ctx button").all_inner_texts()
    check("context menu items", all(any(w in l for l in labels) for w in ("Open","Show in Finder","Download again","Copy link","Trash")), labels)
    pg.screenshot(path=SHOTS+"/06_context.png"); pg.keyboard.press("Escape"); pg.mouse.click(5,5)
    # sorting + search
    pg.click(".thead .h:has-text('Name')"); pg.fill("input[aria-label='Search downloads']","pic0")
    check("search filters", pg.locator(".row").count()==5, pg.locator(".row").count()); pg.fill("input[aria-label='Search downloads']","")
    # sidebar filter
    pg.click(".side-item:has-text('Failed')"); check("failed filter", pg.locator(".row").count()==1); pg.click(".side-item:has-text('All downloads')")
    # drag & drop of a link
    pg.evaluate("""()=>{const dt=new DataTransfer(); dt.setData('text/plain','%s/small/dropped.bin'); 
       window.dispatchEvent(new DragEvent('drop',{dataTransfer:dt,bubbles:true,cancelable:true}));}""" % O)
    pg.wait_for_selector("#urls"); check("drop opens add dialog with link", O+"/small/dropped.bin" in pg.input_value("#urls")); pg.keyboard.press("Escape")
    # paste
    pg.evaluate("""()=>{const dt=new DataTransfer(); dt.setData('text','%s/small/pasted.bin');
       const e=new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true}); document.body.dispatchEvent(e);}""" % O)
    pg.wait_for_selector("#urls"); check("paste opens add dialog", "pasted.bin" in pg.input_value("#urls")); pg.keyboard.press("Escape")
    # About / Help buttons
    pg.click("button[title=About]"); pg.wait_for_selector("text=Copyright")
    t=pg.inner_text(".modal"); check("About shows name, version, links and copyright", "Crimson Download Manager" in t and "Version 1.2.3" in t and "Arshan Najafi" in t and "https://arshan-najafi.com/links" in t and "linktr.ee" not in t, t[:250])
    pg.screenshot(path=SHOTS+"/14_about.png"); pg.click("button:has-text('Close')")
    pg.click("button[title=Help]"); pg.wait_for_selector("text=Adding downloads")
    check("Help explains adding, queues, managing files", all(w in pg.inner_text(".modal") for w in ("Queues & schedule","Managing files","Keyboard shortcuts")))
    pg.keyboard.press("Escape")
    # create a NEW queue from inside the Add dialog (plain + scheduled)
    import datetime as _dt
    _h1 = (_dt.datetime.now().hour + 3) % 24
    _h2 = (_h1 + 3) % 24
    _s1, _s2 = f"{_h1:02d}:00", f"{_h2:02d}:00"
    pg.keyboard.press("Control+b"); pg.wait_for_selector("#urls")
    pg.fill("#urls", O+"/small/nq[1-3].bin")
    pg.select_option("select[aria-label=Queue]", "__new__"); pg.wait_for_selector("[aria-label='New queue']")
    pg.fill("[aria-label='New queue'] input[type=text]", "Night owl")
    pg.fill("[aria-label='New queue'] input[type=number]", "3")
    pg.click("[aria-label='New queue'] input[type=checkbox]"); pg.wait_for_selector("[aria-label='New queue'] input[type=time]")
    pg.locator("[aria-label='New queue'] input[type=time]").nth(0).fill(_s1)
    pg.locator("[aria-label='New queue'] input[type=time]").nth(1).fill(_s2)
    pg.screenshot(path=SHOTS+"/15_new_queue.png")
    pg.click("text=Download later"); time.sleep(1.2)
    qs=api("/api/state")["queues"]; nq=[q for q in qs if q["name"]=="Night owl"]
    check("new queue created with name, max parallel and schedule", len(nq)==1 and nq[0]["maxConcurrent"]==3 and nq[0]["schedule"]["enabled"] and nq[0]["schedule"]["start"]==_s1 and nq[0]["schedule"]["stop"]==_s2, qs)
    items=[d for d in api("/api/state")["downloads"] if d["queueId"]==(nq[0]["id"] if nq else "")]
    check("the 3 batch links landed in the new queue (waiting)", len(items)==3 and all(d["status"]=="Queued" for d in items), items)
    check("new queue shows in the sidebar", pg.locator(".side-item:has-text('Night owl')").count()==1)
    # plain new queue, start immediately
    pg.keyboard.press("Control+n"); pg.wait_for_selector("#urls"); pg.fill("#urls", O+"/small/plainq.bin")
    pg.select_option("select[aria-label=Queue]", "__new__"); pg.fill("[aria-label='New queue'] input[type=text]", "Plain")
    pg.click("button:has-text('Start')"); time.sleep(1.5)
    qs=api("/api/state")["queues"]; check("second new queue (no schedule) created", any(q["name"]=="Plain" and not q["schedule"]["enabled"] for q in qs), qs)
    # settings
    pg.click("button[aria-label=Settings]"); pg.wait_for_selector("text=Default download folder")
    pg.screenshot(path=SHOTS+"/07_settings.png")
    pg.select_option(".modal select >> nth=0","light"); time.sleep(1.0)
    check("theme switches live + persists", pg.evaluate("document.documentElement.getAttribute('data-theme')")=="light")
    pg.screenshot(path=SHOTS+"/08_light_settings.png"); pg.keyboard.press("Escape")
    pg.screenshot(path=SHOTS+"/09_light_main.png")
    api("/api/settings",{"theme":"dark"})
    # browser pairing prompt
    EXT="chrome-extension://abcdefghijklmnopabcdefghijklmnop"
    r=api("/api/pair/request",{"name":"Google Chrome"},origin_hdr=EXT,token=None); time.sleep(1.2)
    check("pair prompt appears with code", pg.locator(".pairbig").count()==1 and pg.inner_text(".pairbig")==r["code"])
    pg.screenshot(path=SHOTS+"/10_pair.png"); pg.click("button:has-text('Allow')"); time.sleep(0.8)
    st=api("/api/pair/status?id="+r["id"],token=None) if False else json.loads(urllib.request.urlopen(B+"/api/pair/status?id="+r["id"]).read())
    check("pairing approved from UI", st["status"]=="approved" and st.get("token","").startswith("cdm_"))
    # capture ask dialog
    api("/api/settings",{"captureMode":"ask"})
    api("/api/capture",{"url":O+"/small/fromchrome.zip"},origin_hdr=EXT,token=st["token"]); time.sleep(1.2)
    check("capture dialog appears", pg.locator("text=Download file info").count()==1)
    pg.screenshot(path=SHOTS+"/11_capture.png"); pg.click("button:has-text('Start download')")
    pg.wait_for_function("[...document.querySelectorAll('.row .t')].some(e=>e.textContent==='fromchrome.zip')", timeout=10000)
    # remove with confirm + delete file
    pg.fill("input[aria-label='Search downloads']","fromchrome"); time.sleep(0.8); pg.locator(".row").first.click(); pg.keyboard.press("Control+Backspace")
    pg.wait_for_selector("text=Move 1 file to the Trash?"); pg.click("button:has-text('Move to Trash')"); time.sleep(1.0)
    check("remove+trash removes row and file", pg.locator(".row").count()==0 and not os.path.exists(dl+"/fromchrome.zip"))
    pg.fill("input[aria-label='Search downloads']","")
    # narrow window
    pg.set_viewport_size({"width":900,"height":600}); time.sleep(0.5); pg.screenshot(path=SHOTS+"/12_narrow.png")
    sw=pg.evaluate("document.querySelector('.table-wrap').scrollWidth-document.querySelector('.table-wrap').clientWidth")
    check("no horizontal scroll at 900px (status/actions reachable)", sw<=1, sw)
    hv=pg.evaluate("[...document.querySelectorAll('.thead > *')].filter(e=>e.offsetParent!==null).length")
    rv=pg.evaluate("[...document.querySelector('.row').children].filter(e=>e.offsetParent!==null).length")
    check("header and row show the same number of columns at 900px", hv==rv, (hv,rv))
    pg.set_viewport_size({"width":1000,"height":600}); time.sleep(0.3)
    hv=pg.evaluate("[...document.querySelectorAll('.thead > *')].filter(e=>e.offsetParent!==null).length")
    rv=pg.evaluate("[...document.querySelector('.row').children].filter(e=>e.offsetParent!==null).length")
    check("header and row show the same number of columns at 1000px", hv==rv, (hv,rv))
    pg.screenshot(path=SHOTS+"/13_1000.png")
    # engine disappears -> banner
    br.close()
finally:
    p.terminate(); org.shutdown(); shutil.rmtree(tmp,ignore_errors=True)
print("PASS (%d):"%len(ok)); [print("  +",x) for x in ok]
print("PROBLEMS (%d):"%len(problems)); [print("  -",x) for x in problems]
