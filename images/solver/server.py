import asyncio
import time
from aiohttp import web
from camoufox.async_api import AsyncCamoufox

# Only let this many browsers run at once. Each one uses a few hundred MB,
# and Prowlarr may send several requests together.
browser_slots = asyncio.Semaphore(2)


# ---------- the solving logic (your step 2 code, reorganized) ----------

async def real_page_showing(page):
    try:
        title = await page.title()
    except Exception:
        return False                      # page vanished mid-reload
    if "Just a moment" in title or title.startswith("Loading"):
        return False
    return True


async def click_turnstile(page):
    for f in page.frames:
        if "challenges.cloudflare.com" in f.url:
            element = await f.frame_element()
            box = await element.bounding_box()
            if box:
                x = box["x"] + 25
                y = box["y"] + box["height"] / 2
                await page.mouse.click(x, y)
                return True
    return False


async def solve(url, timeout):
    """Open url in Camoufox, get past any challenge, and return the results.
    Raises TimeoutError if the real page never shows up."""
    async with AsyncCamoufox(headless="virtual", os="linux",
                             disable_coop=True, humanize=True) as browser:
        page = await browser.new_page()

        # Remember the status code of the latest full page load.
        # The challenge page is a 403; the real page after it is usually 200.
        last_status = {"code": 0}

        def on_response(response):
            if (response.request.is_navigation_request()
                    and response.frame == page.main_frame):
                last_status["code"] = response.status

        page.on("response", on_response)

        await page.goto(url)
        start = time.monotonic()
        clicked = False
        saw_challenge = False

        # Loop until the real page is showing. On sites with no challenge,
        # this is true right away and the loop never runs.
        while not await real_page_showing(page):
            saw_challenge = True
            elapsed = time.monotonic() - start
            if elapsed > timeout:
                raise TimeoutError(f"challenge not solved after {timeout} seconds")
            if not clicked and elapsed > 3:
                if await click_turnstile(page):
                    clicked = True
            await asyncio.sleep(1)

        await page.wait_for_load_state("load")

        return {
            "saw_challenge": saw_challenge,
            "url": page.url,
            "status": last_status["code"],
            "html": await page.content(),
            "cookies": await page.context.cookies(),
            "user_agent": await page.evaluate("navigator.userAgent"),
        }


# ---------- the web server (FlareSolverr's API) ----------

async def handle_v1(request):
    start_ms = int(time.time() * 1000)

    try:
        body = await request.json()
    except Exception:
        return error_reply("request body must be JSON", start_ms, 400)

    if body.get("cmd") != "request.get":
        return error_reply(f"unsupported cmd: {body.get('cmd')}", start_ms, 400)
    if not body.get("url"):
        return error_reply("missing url", start_ms, 400)

    # FlareSolverr's maxTimeout is in milliseconds; solve() wants seconds
    timeout = body.get("maxTimeout", 60000) / 1000

    try:
        async with browser_slots:
            result = await solve(body["url"], timeout)
    except Exception as e:
        print("solve failed:", repr(e))
        return error_reply(str(e), start_ms, 500)

    message = "Challenge solved!" if result["saw_challenge"] else "Challenge not detected!"
    print(message, body["url"])

    return web.json_response({
        "status": "ok",
        "message": message,
        "solution": {
            "url": result["url"],
            "status": result["status"],
            "headers": {},
            "response": result["html"],
            "cookies": result["cookies"],
            "userAgent": result["user_agent"],
        },
        "startTimestamp": start_ms,
        "endTimestamp": int(time.time() * 1000),
        "version": "0.1.0",
    })


def error_reply(message, start_ms, http_code):
    return web.json_response({
        "status": "error",
        "message": message,
        "startTimestamp": start_ms,
        "endTimestamp": int(time.time() * 1000),
        "version": "0.1.0",
    }, status=http_code)


async def handle_root(request):
    # A quick "are you alive?" check. Kubernetes will use this later.
    return web.json_response({"msg": "Solver is ready!", "version": "0.1.0"})


app = web.Application()
app.router.add_post("/v1", handle_v1)
app.router.add_get("/", handle_root)

if __name__ == "__main__":
    web.run_app(app, host="0.0.0.0", port=8191)
