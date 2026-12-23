> **Draft — not legal advice; pending review.** Version 0.2, 2026-12-23 (reviewed). Not published. This is an informational draft, creates no attorney-client relationship, and needs review by a qualified lawyer. Items marked **[GAP]** must be confirmed before publishing.

# SafeAscent Privacy Policy

**Last updated:** [EFFECTIVE DATE] · **Version:** [VERSION]

## In short

- SafeAscent has no accounts. We do not ask for your name or email to use it.
- Our servers and providers receive technical data, such as your IP address, when you load the site.
- The map comes from Mapbox, which receives data from your browser and stores an ID there. We store one note in your browser that you saw our first-visit notice.
- We show no ads and we do not sell or share your personal information for advertising.
- Accident records on the site describe real people. **To ask us to correct or remove one, email sebastianfrazier26@gmail.com.**

## 1. Who we are

SafeAscent (safeascent.us) is operated by Sebastian Frazier, an individual in the United States. Contact: sebastianfrazier26@gmail.com. This policy covers safeascent.us, www.safeascent.us and api.safeascent.us. The site is intended for users in the United States. See also our [Terms of Use](https://safeascent.us/terms).

## 2. What we collect, why, and for how long

| Data | How we get it | Why | How long |
|---|---|---|---|
| IP address, date and time, page or API address requested, browser type, referring page | Automatically, in hosting and web server logs | Run, secure and fix the service | **[GAP — confirm the Railway plan's log retention and any other log copies]** |
| Route and area searches, selected routes and dates | Sent by your browser to our API; search text can appear in request logs | Answer your request | Same as logs above |
| IP address (for IPv6, only its first half), in a request counter | Automatically, when your browser calls our API | Limit how often one address can call the API | Deleted automatically after about one minute |
| Error reports: error message, where in the code it happened, the page or API path without its query string, browser and operating system type. Timing data for about 5% of page loads and API requests | Automatically, from the website and our servers, through Sentry | Find and fix faults and slow pages | **[GAP — confirm Sentry retention on our plan]** |
| Your email address and message | Only if you email us | Reply and handle your request | As long as needed to handle it and keep a record **[GAP — confirm period]** |

We do not use your browser's GPS location. We do not build profiles of visitors. We do not use visitor data to train AI models.

## 3. Cookies and browser storage

SafeAscent's own code sets no cookies and uses no analytics or advertising tools. It stores one item in your browser's local storage (or, if that is blocked, session storage): `safeascent.notice.accepted`, holding the version of the first-visit notice you accepted, so we do not show it again. It holds nothing else and is not sent to us.

The Mapbox map library that runs on our page does store data in your browser:

- entries in local storage, with names beginning `mapbox.eventData`, including a random ID used in usage events sent to Mapbox;
- cached map data (a cache named `mapbox-tiles`), so the map loads faster.

You can clear these in your browser's settings. **[GAP — verify on the live site with browser developer tools that no cookie is set by the site, its host or Mapbox.]**

## 4. Who receives data

| Recipient | What they receive | Purpose |
|---|---|---|
| Railway (hosting; our cache runs in Railway's US East region **[GAP — confirm the region of the web and API services]**) | Requests to the site and API, including IP address | Hosting, logs and the request counter above |
| Mapbox | Your IP address, the map areas you view, browser details and the random ID above, sent directly from your browser | Draw the map. See [Mapbox's privacy policy](https://www.mapbox.com/legal/privacy) |
| Sentry **[GAP — confirm error reporting is switched on in production and that Sentry's "Prevent Storing of IP Addresses" setting is on]** | The error reports and timing data above. We tell Sentry's software not to send names, IP addresses, cookies, request headers, query strings or form contents. Your browser sends website error reports directly to Sentry, so Sentry sees your IP address when it receives them; we have set Sentry not to store it | Error tracking |
| Google (Gmail, our email provider) | Messages you send us | Email |

Other providers support the service and do not receive your details from us:

- Neon (database host).
- Open-Meteo (weather): our servers send route coordinates and dates.
- Open-Elevation and the U.S. Geological Survey (elevation): our servers send route coordinates.
- healthchecks.io (job monitoring): our servers send signals that scheduled jobs ran or failed.

Some pages link to other sites, such as Mountain Project. Those sites have their own privacy practices.

We may also disclose information if the law requires it, to protect people's safety or our rights, or to a successor that takes over the service, which must honor this policy for data already collected.

## 5. Selling, sharing, tracking and browser signals

We do not sell personal information. We do not share it for cross-context behavioral advertising. We do not track you across other websites.

We do not respond to "Do Not Track" or Global Privacy Control signals, because we do not sell, share or track in the ways those signals are meant to stop.

## 6. People named or described in accident records

The site shows records of climbing and mountain accidents from public sources: the American Alpine Club, avalanche centers and the U.S. National Park Service. A record can include the date, place, route, type of accident, injury severity (including death), age range, activity, a description from the report, and the source. Descriptions can identify people. The site shows descriptions as stored and does not filter names out.

- **Why:** to estimate risk and help climbers learn from past accidents.
- **Sources:** the publications and public records above. We do not collect this from the people themselves.
- **Processing:** we use automated tools to extract facts from reports, place accidents on a map and match them to routes. To place some accidents on the map, text from the reports was sent to Google's geocoding service; we are replacing those points with other sources (such as U.S. Geological Survey place names, route locations and OpenStreetMap) where one exists, and keep Google's only where none does. To match reports to routes, the full report text may be sent to Anthropic's AI service. **[GAP — confirm whether the Anthropic matching step has run; if it has, say "was sent".]**
- **Display:** we keep report text as we received it. For each route, visitors can read the report descriptions (long ones may be shortened on screen) and download them in full in the route's JSON export. A CSV export holds shortened text. We do not offer a bulk listing of accident records, and we limit how fast the API can be called.
- **Correction or removal:** **if a record is about you or a family member, email sebastianfrazier26@gmail.com.** We will review requests to correct, anonymize or remove it and reply within 45 days **[GAP — owner to confirm 45 days]**. Removing a record from the site may not remove it from the original source or from copies others have already downloaded.

Accident records can concern health and death. Please treat them with respect.

## 7. Your choices and rights

You can ask us what information we hold about you, and ask us to correct or delete it, by emailing sebastianfrazier26@gmail.com. We may need to verify that a request comes from you. Because we have no accounts, we often cannot link log entries to a person. Depending on your state, you may have further rights and a right to appeal. Reply to our decision to appeal. We will not treat you differently for making a request.

## 8. Children

The Service is not directed to children under 13, and we do not knowingly collect their personal information. If you believe a child has sent us information, email sebastianfrazier26@gmail.com and we will delete it.

## 9. Security

We use reasonable measures designed to protect information, including encrypted (HTTPS) connections to the site. No method of transmission or storage is 100% secure. If a breach affects your information, we will act as the law requires, including giving any required notices.

## 10. Where data is processed

The Service is intended for users in the United States. Our providers process data in the United States and may process it in other countries where they operate.

## 11. Changes

We will post changes here with a new date and a summary below. For material changes we will also show a notice on the site. We will not apply a material new use to data already collected without asking where the law requires it.

| Version | Date | Change |
|---|---|---|
| 0.1 | 2026-12-21 | First draft |
| 0.2 | 2026-12-23 | Review: first-visit notice storage, rate-limit counter, error reports as built, providers, geocoding |

## 12. Contact

sebastianfrazier26@gmail.com
