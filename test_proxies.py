import asyncio
import json
from pathlib import Path
from playwright.async_api import async_playwright
from urllib.parse import urlparse

async def test_single_proxy(proxy_config: str):
    """
    Tests a single proxy by launching a visible browser and navigating to Google.
    Handles proxy authentication correctly.
    """
    print(f"Testing proxy: {proxy_config}...")
    
    # Parse the proxy URL to separate credentials from the server address
    parsed_url = urlparse(proxy_config)
    
    proxy_server = f"{parsed_url.scheme}://{parsed_url.hostname}:{parsed_url.port}"
    proxy_username = parsed_url.username
    proxy_password = parsed_url.password

    browser = None
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=False,
                proxy={
                    "server": proxy_server,
                    "username": proxy_username,
                    "password": proxy_password
                }
            )
            context = await browser.new_context()
            page = await context.new_page()

            print("Navigating to https://www.google.com...")
            # Increased timeout slightly for manual inspection
            await page.goto("https://www.google.com", timeout=20000, wait_until="domcontentloaded")
            
            page_title = await page.title()
            print(f"✅✅✅ PROXY SUCCESSFUL! ✅✅✅")
            print(f"Successfully loaded page. Title: '{page_title}'")
            
            print("Browser will close in 15 seconds.")
            await asyncio.sleep(15)
            
            await browser.close()
            browser = None

    except Exception as e:
        print(f"\n--- ❌ PROXY FAILED ❌ ---")
        print(f"Error testing proxy {proxy_config}:")
        print(f"{e}")
        print("--------------------------\n")
        input("The browser window will remain open for inspection. Press Enter to close it...")

    finally:
        if browser:
            await browser.close()


async def main():
    """
    Main function to load proxies and test them one by one.
    """
    proxies_path = Path("proxies.json")
    if not proxies_path.exists():
        print(f"Error: {proxies_path} not found.")
        return

    with open(proxies_path, "r") as f:
        proxies = json.load(f)

    if not proxies:
        print("No proxies found in proxies.json")
        return

    # Let's test the first proxy in the list
    first_proxy = proxies[0]
    
    # The proxy format is http://user:pass@host:port
    # Playwright needs it as http://host:port and user/pass separately
    # But for simple cases, we can pass the full string to the server arg.
    
    await test_single_proxy(first_proxy)


if __name__ == "__main__":
    asyncio.run(main())
