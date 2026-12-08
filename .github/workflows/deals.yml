name: Amazon-Deals

on:
  schedule:
    - cron: "7,27,47 * * * *"   # dreimal pro Stunde; fällt ein Lauf aus, übernimmt der nächste
  workflow_dispatch:

permissions:
  contents: write
  pages: write
  id-token: write

concurrency:
  group: amazon-deals
  cancel-in-progress: false

jobs:
  bot:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    outputs:
      changed: ${{ steps.bot.outputs.changed }}
    steps:
      - uses: actions/checkout@v5

      - uses: actions/setup-python@v6
        with:
          python-version: "3.12"

      - run: pip install requests

      - id: pages
        uses: actions/configure-pages@v5

      - id: bot
        name: Prüfen, einplanen, erinnern
        env:
          KEEPA_API_KEY: ${{ secrets.KEEPA_API_KEY }}
          NTFY_TOPIC: ${{ secrets.NTFY_TOPIC }}
          TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
          SITE_URL: ${{ steps.pages.outputs.base_url }}
        run: python deal_bot.py

      - name: Merkliste speichern
        if: steps.bot.outputs.changed == 'true'
        run: |
          git config user.name "deal-bot"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add state
          git diff --cached --quiet || git commit -m "Deals $(date -u '+%F %H:%M')"
          git pull --rebase -q || true
          git push

      - name: Webseite hochladen
        if: steps.bot.outputs.changed == 'true'
        uses: actions/upload-pages-artifact@v4
        with:
          path: site

  seite:
    needs: bot
    if: needs.bot.outputs.changed == 'true'
    runs-on: ubuntu-latest
    environment:
      name: github-pages
      url: ${{ steps.deploy.outputs.page_url }}
    steps:
      - id: deploy
        uses: actions/deploy-pages@v4
