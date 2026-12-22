# U3 — Use InvestApp from the phone alone

**Goal:** open InvestApp from the phone with no computer on. That needs a machine that is always
on, a private way to reach it, and a home-screen icon.

**Status (2026-12-22):** everything that does not depend on the host is built. The host is the
user's decision. Nothing has been deployed and no account created.

## Recommendation

Rent a small cloud server and reach it through Tailscale, with no public port. If a spare
computer at home can stay on, use that instead: same setup, no rent, and the data stays at home.

- Buying a new home box costs about €330 today, because memory prices rose sharply in 2026. At
  about €104 a year for the server against €30 for electricity, the box pays off after about
  4.5 years.
- The server is billed by the hour, so a trial week costs about €2 and can be cancelled.
- Tailscale removes the public login page, the domain name and the certificate upkeep that a
  server open to the internet needs.

## Options

Prices checked on 2026-12-22. Server prices include 22% Italian VAT.

| | A. Home box + Tailscale | B. Cloud server + public HTTPS | C. Cloud server + Tailscale |
|---|---|---|---|
| Buy | €0 with a spare machine; about €330 for a new N150 mini PC (16 GB, 512 GB) | €0 | €0 |
| Run, per year | about €30 electricity | about €104, plus a domain (about €10–15, estimate) | about €104 |
| Three years | €90 (spare) or €420 (new) | about €345 | about €310 |
| Set-up | 2–3 hours (estimate) | 2–3 hours (estimate) | 1–2 hours (estimate) |
| Upkeep | system updates; power and internet cuts at home | system updates matter more: anyone can reach the login page | system updates |
| Who can reach it | your own devices | anyone, up to the login | your own devices |
| Where the data is | at home | on the provider's disk | on the provider's disk |
| On the phone | Tailscale app stays connected | nothing extra | Tailscale app stays connected |

### With the user's own domain

The user already owns a domain with a website on it. That changes how the phone reaches the app, not
where the app runs:

- **The website's hosting cannot run InvestApp** if it is serverless, as it appears to be (to
  confirm). The app is one process that stays on, runs scheduled jobs and writes to a database file.
  Cloudflare's container service, for example, starts with a fresh disk after every sleep
  ([docs](https://developers.cloudflare.com/containers/faq/)).
- **Option B** no longer needs a domain bought: about €104 a year, €310 over three years.
- **Option D, a subdomain through Cloudflare Tunnel + Access**, works in front of either host. The
  host opens no port, and Cloudflare asks for its own sign-in before anyone sees InvestApp's. The
  phone needs no extra app. It is free for up to 50 users
  ([plan](https://www.cloudflare.com/plans/sase-zero-trust.md)), but the domain's DNS must be on
  Cloudflare ([docs](https://developers.cloudflare.com/tunnel/get-started/)). Drawbacks: two
  sign-ins, traffic is decrypted at Cloudflare, and the subdomain is publicly known.

Tailscale stays the first choice because fewer parties see the data. If keeping the Tailscale app
connected is a nuisance, D can replace it later on the same host, without moving data. With D, check
that Access lets `/static/*` through without a sign-in, or the home-screen icon may not load.

How the figures are built:

- **Cloud:** Hetzner CX23 (2 vCPU, 4 GB, 40 GB) €5.49 + IPv4 €0.50 + backups 20% (€1.10) = €7.09 a
  month, €8.65 with VAT ([costgoat](https://costgoat.com/pricing/hetzner),
  [trackvps](https://trackvps.com/hetzner-cloud-pricing)).
- **Mini PC:** cheapest N150 with memory and disk, in stock in the EU: €329.99
  ([minipc.sh](https://minipc.sh/eu/processors/intel-n150?noBarebone=1)). It idles at 7–9 W
  ([measurements](https://bishalkshah.com.np/blog/low-power-homelab-n100-mini-pc)): about 70 kWh a
  year at 0.434 €/kWh ([Q4 2026](https://bolletta-energia.it/comparazione/costo-kwh)).
- **Raspberry Pi 5:** the 4 GB board alone lists at $110 after four price rises in 2026
  ([overview](https://raspberry.tips/en/raspberrypi-tutorials/raspberry-pi-alternatives-sbc)).
  Power supply, case and disk come on top, so it saves less than it used to.
- **Tailscale:** the Personal plan is free for up to 6 users, non-commercial use
  ([pricing](https://tailscale.com/pricing?plan=personal)).

## Risks to check in the trial week

- **Yahoo limits:** Yahoo sometimes answers "too many requests". Whether a cloud address is
  treated worse than a home one is not documented. Watch quote coverage on the Dashboard for a week.
  If it drops, option A is the fallback and the same files move over.
- **Machine name:** Tailscale's HTTPS publishes the machine name in a public certificate list
  ([docs](https://tailscale.com/docs/how-to/set-up-https-certificates)). Pick a neutral name.
- **Copies:** nightly copies sit on the same disk as the database. Copy one elsewhere now and
  then, or keep the provider's backups on.

## Built (independent of the host)

- [x] Web-app manifest, icons, full-screen launch; chart library served by the app, not a CDN
- [x] Sign-in page with a 30-day session, sign-out, limit on failed attempts
- [x] Requests sent by other websites refused; pages cannot be framed
- [x] No start in production without a username and password
- [x] Docker image includes the asset lists and catalog scripts it needs; compose file with restart
      policy, health check and the database on a volume
- [x] Weekly and monthly jobs missed during downtime run after the restart
- [x] Nightly database copies without keys or passwords; JSON import restores holdings

There is no offline mode: without a connection the app does not open.

## Steps after the host is chosen (A or C)

1. **User:** create the server account (C) or prepare the box (A); install Docker and Tailscale on
   it; install Tailscale on the phone and sign in to the same account.
2. Clone the repository on the host, copy `.env.example` to `.env`, set the login and the keys,
   run `docker compose up -d --build`.
3. Move the data (README, "Restore a full database copy"). Enter keys in `.env`: copies do not
   contain them.
4. Enable HTTPS in the Tailscale admin console, then run `tailscale serve --bg 8080` on the host.
5. Open the `https://…ts.net` address on the phone, sign in, add to the home screen.
6. Stop the laptop's instance, so alerts and paid AI jobs do not run twice.
7. Check after a week: quote coverage, job history on the System page, files in `/data/backups`.

Option D replaces steps 4 and 5: put `cloudflared` on the host pointing at `http://127.0.0.1:8080`, and add
an Access rule that allows only the user's e-mail address before publishing the subdomain.

Option B replaces Tailscale with a domain, ports 80/443 open, and an HTTPS proxy such as Caddy on
the host forwarding to `127.0.0.1:8080`.

**Done when:** with every computer off, the phone opens the app from its icon, shows today's
prices, and the Sunday jobs appear in the job history.
