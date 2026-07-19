const readline = require("readline");
const path = require("path");
const { logger } = require("../utils/logger");
const { sleep } = require("../utils/sleep");

function waitForEnter(promptText) {
  const rl = readline.createInterface({
    input: process.stdin,
    output: process.stdout,
  });

  return new Promise((resolve) => {
    rl.question(promptText, () => {
      rl.close();
      resolve();
    });
  });
}

async function screenshot(page, name) {
  const file = path.join(__dirname, "..", "screenshots", `${name}.png`);
  await page.screenshot({ path: file, fullPage: true }).catch(() => {});
  return file;
}

async function isLoggedIn(page) {
  const url = page.url().toLowerCase();
  if (url.includes("/login")) {
    return false;
  }

  return page.evaluate(() => {
    const text = (document.body?.innerText || "").toLowerCase();
    const urlNow = window.location.href.toLowerCase();
    return (
      urlNow.includes("fowelcome") ||
      urlNow.includes("/auth/") ||
      text.includes("return dashboard") ||
      text.includes("welcome") && text.includes("gstin")
    );
  });
}

/**
 * Login to GST portal.
 * Fills username/password automatically, pauses for manual CAPTCHA, then clicks Login.
 */
async function login(page) {
  const baseUrl = (process.env.GST_URL || "https://services.gst.gov.in").replace(
    /\/$/,
    ""
  );
  const username = process.env.GST_USERNAME;
  const password = process.env.GST_PASSWORD;

  if (!username || username.includes("REPLACE_WITH")) {
    throw new Error("Set GST_USERNAME in .env before running.");
  }
  if (!password || password.includes("REPLACE_WITH")) {
    throw new Error("Set GST_PASSWORD in .env before running.");
  }

  const loginUrl = `${baseUrl}/services/login`;
  logger.info(`Navigating to ${loginUrl}`);
  // GST portal never goes fully idle (polling) — avoid networkidle2
  await page.goto(loginUrl, { waitUntil: "domcontentloaded", timeout: 120000 });
  await sleep(2000);

  const usernameSelectors = [
    "#username",
    'input[name="username"]',
    'input[formcontrolname="username"]',
    'input[placeholder*="Username" i]',
    'input[type="text"]',
  ];
  const passwordSelectors = [
    "#user_pass",
    "#password",
    'input[name="password"]',
    'input[formcontrolname="password"]',
    'input[type="password"]',
  ];

  let usernameInput = null;
  for (const selector of usernameSelectors) {
    const el = await page.$(selector);
    if (el) {
      usernameInput = selector;
      break;
    }
  }

  let passwordInput = null;
  for (const selector of passwordSelectors) {
    const el = await page.$(selector);
    if (el) {
      passwordInput = selector;
      break;
    }
  }

  if (!usernameInput || !passwordInput) {
    await screenshot(page, "login-fields-missing");
    throw new Error(
      "Could not find username/password fields on login page. Screenshot saved to screenshots/login-fields-missing.png"
    );
  }

  await page.click(usernameInput, { clickCount: 3 });
  await page.type(usernameInput, username, { delay: 30 });
  await page.click(passwordInput, { clickCount: 3 });
  await page.type(passwordInput, password, { delay: 30 });

  logger.info("Username and password filled.");
  console.log("");
  console.log("⚠ 1) Type the CAPTCHA in the browser window");
  console.log("   2) Come back here and press Enter");
  console.log("   (Or click LOGIN yourself in the browser, then press Enter here)");
  console.log("");

  await waitForEnter(">>> Press Enter after CAPTCHA is done: ");

  // User may have already clicked LOGIN in the browser
  if (await isLoggedIn(page)) {
    logger.success("Already on post-login page — skipping Login click.");
  } else {
    logger.info("Clicking LOGIN...");

    const loginButtonSelectors = [
      'button[type="submit"]',
      "#login",
      'input[type="submit"]',
      "button.btn-primary",
    ];

    let clicked = false;
    for (const selector of loginButtonSelectors) {
      try {
        const btn = await page.$(selector);
        if (btn) {
          await btn.click();
          clicked = true;
          break;
        }
      } catch {
        // try next
      }
    }

    if (!clicked) {
      clicked = await page.evaluate(() => {
        const btn = Array.from(
          document.querySelectorAll("button, input, a")
        ).find((el) => {
          const text = (el.innerText || el.value || "").toLowerCase();
          return text.includes("login") || text.includes("sign in");
        });
        if (btn) {
          btn.click();
          return true;
        }
        return false;
      });
    }

    if (!clicked) {
      await page.keyboard.press("Enter");
    }

    logger.info("Login submitted. Waiting for welcome / dashboard...");

    try {
      await page.waitForFunction(
        () => {
          const url = window.location.href.toLowerCase();
          const text = (document.body?.innerText || "").toLowerCase();
          if (url.includes("/login")) {
            return false;
          }
          return (
            url.includes("fowelcome") ||
            url.includes("/auth/") ||
            text.includes("return dashboard") ||
            (text.includes("welcome") && text.includes("gstin"))
          );
        },
        { timeout: 90000 }
      );
    } catch (error) {
      await screenshot(page, "login-failed");
      throw new Error(
        `Login did not reach dashboard. Check CAPTCHA/credentials. Screenshot: screenshots/login-failed.png (${error.message})`
      );
    }
  }

  await sleep(2000);
  await dismissPostLoginModals(page);
  await screenshot(page, "after-login");
  logger.success(`Logged in successfully. URL: ${page.url()}`);
}

/**
 * Dismiss GST portal popups that block navigation after login.
 * Main one: Aadhaar / E-KYC modal → click "REMIND ME LATER"
 * XPath: /html/body/adhr-table/div/div/div/div[2]/a[2]
 */
async function dismissPostLoginModals(page) {
  logger.info('Dismissing post-login popups (REMIND ME LATER)...');

  try {
    await page.waitForSelector("adhr-table", { timeout: 8000 });
  } catch {
    // Popup may not always show
  }

  const result = await page.evaluate(() => {
    const xpath = "/html/body/adhr-table/div/div/div/div[2]/a[2]";
    const byXpath = document.evaluate(
      xpath,
      document,
      null,
      XPathResult.FIRST_ORDERED_NODE_TYPE,
      null
    ).singleNodeValue;

    if (byXpath) {
      byXpath.click();
      return { ok: true, how: "xpath" };
    }

    const nodes = Array.from(
      document.querySelectorAll("adhr-table a, adhr-table button, a, button")
    );
    const remind = nodes.find((node) => {
      const t = (node.innerText || node.textContent || "")
        .replace(/\s+/g, " ")
        .trim()
        .toLowerCase();
      return t.includes("remind me later");
    });

    if (remind) {
      remind.scrollIntoView({ block: "center" });
      remind.click();
      return { ok: true, how: "text" };
    }

    const adhrLinks = document.querySelectorAll(
      "adhr-table div > div > div > div:nth-child(2) > a"
    );
    if (adhrLinks.length >= 2) {
      adhrLinks[1].click();
      return { ok: true, how: "adhr-table a[2]" };
    }

    return { ok: false, how: null };
  });

  if (result.ok) {
    logger.success(`Clicked "REMIND ME LATER" (${result.how}).`);
    await sleep(2000);
  } else {
    logger.info("No Aadhaar popup found (or already dismissed).");
  }
}

module.exports = {
  login,
  waitForEnter,
  screenshot,
  isLoggedIn,
  dismissPostLoginModals,
};
