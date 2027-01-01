# Deal finder Germany

Watches eBay for new offers **in Germany** and sends them to Telegram, with picture,
price and link. It marks offers that cost much less than usual, and very cheap ones
from new sellers. It never buys anything.

```bash
cd deal-finder
docker compose up -d --build
```

Then open <http://deals.localhost:8081>. **Settings** explains how to get the free
eBay keys and the Telegram bot.

- It uses eBay's official Browse API and stays below the daily limit of 5000 requests.
- "Usual" is the middle price, with shipping, of up to 100 similar offers.
- "Pick up near me" finds only offers that can be picked up within the distance.
- On the disk are the keys, the searches and the numbers of offers already shown. No
  offers and nothing about sellers.
