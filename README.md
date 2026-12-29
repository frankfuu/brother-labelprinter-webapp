# Label printer

Web page for printing text labels on a Brother QL-820NWB from any device on the local network.

    docker compose up -d --build

Then open `http://<this computer's IP>:8013`.

Set `PRINTER_IP` and `DEFAULT_LABEL` in `docker-compose.yml`, then run the command again.

## Good to know

- **Sent, not printed.** The printer doesn't confirm prints over the network. The app reads its status over
  SNMP before sending (wrong roll, cover open) and for a few seconds after, and reports errors.
- **Black/red 62mm roll (DK-22251)** needs the "black/red roll" size, even for black text.
  With that size selected, each text area has an "All red" checkbox,
  or select some words and tap the button to colour only those. They are stored as `[[red words]]`.
- **No login.** Anyone on the network can print. Don't forward port 8013 on your router.
- Long labels are capped at 300mm, and a job at 50 copies.

## Tests

No printer or network needed:

    docker build --target test -t label-printer-test .
    docker run --rm --network none label-printer-test

`app/render.py` draws the label, `app/printer.py` talks to the printer, `app/main.py` is the web app.
