# FAQ

## Why doesn't my password show while I type it?

For security reasons, passwords are not displayed as you type them. Just enter your password and hit enter.

If your password is not working, make sure it contains only ASCII characters.

## Why am I getting an error while logging in?

There are several reasons why you might be unable to log into your account:

**Wrong email/password combination:** Double-check that you are using the correct credentials.

**Two-factor authentication or captcha:** Gameforge may require an additional challenge before allowing the login.

**Rejected blackbox token:** Ikabot needs a valid Gameforge blackbox token during lobby login. If the generated token does not match the browser context used by the login request, Gameforge may reject it with HTTP `409`.

If your credentials work in the browser but Ikabot still fails, check the [Blackbox Token](https://github.com/Ikabot-Collective/ikabot/wiki/Blackbox-Token) wiki page. You can try configuring regional settings, using the manual payload helper, or using the `gf-token-production` cookie fallback.

## What is an "Invalid blackbox token"?

A blackbox token is generated from browser-like signals such as user-agent, locale, timezone, device/browser properties, and current browser state.

This error usually means Gameforge rejected the token Ikabot tried to use. It can happen if the generated token does not match the login request context, or if Gameforge temporarily locks the login flow after repeated failures.

Recommended fallbacks:

1. Generate a manual blackbox payload from the helper page.
2. Configure regional settings if your browser/account environment is not using Ikabot's defaults.
3. Use the `gf-token-production` cookie fallback.

The `gf-token-production` cookie fallback is the most reliable option because it reuses a valid Gameforge lobby session created by your browser.

## Will I be banned for using Ikabot?

The risk of being banned is low if you use Ikabot responsibly. However, bans have been reported by users who abused the **Auto-Pirate** feature to generate more than **20k points per day** or repeatedly spammed the **2:30 pirate mission**.

To reduce your risk, we recommend using the **7:30 pirate mission** instead. This is less likely to raise flags in the system.