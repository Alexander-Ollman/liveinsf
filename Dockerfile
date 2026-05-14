FROM python:3.12-slim

# System deps: Chrome + chromedriver (via webdriver-manager at runtime),
# plus build tools for any wheels that need compilation.
RUN apt-get update && apt-get install -y --no-install-recommends \
    wget gnupg ca-certificates unzip curl \
 && install -d -m 0755 /etc/apt/keyrings \
 && wget -q -O- https://dl-ssl.google.com/linux/linux_signing_key.pub \
      | gpg --dearmor -o /etc/apt/keyrings/google-chrome.gpg \
 && echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/google-chrome.gpg] http://dl.google.com/linux/chrome/deb/ stable main" \
      > /etc/apt/sources.list.d/google-chrome.list \
 && apt-get update && apt-get install -y --no-install-recommends google-chrome-stable \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 5015

ENV FLASK_APP=app.py \
    FLASK_RUN_HOST=0.0.0.0 \
    FLASK_RUN_PORT=5015 \
    PYTHONUNBUFFERED=1

CMD ["flask", "run"]
