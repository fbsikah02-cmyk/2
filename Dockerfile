# This Dockerfile is used to build the environment for the browser automation script.

# Use an official Python runtime as a parent image
FROM python:3.11-slim

# Set the working directory in the container
WORKDIR /usr/src/app

# A comment to force a new commit
# Install system dependencies required by Playwright
RUN apt-get update && apt-get install -y \
    wget \
    gnupg \
    ca-certificates \
    fonts-liberation \
    fonts-unifont \
    libappindicator3-1 \
    libasound2 \
    libatk-bridge2.0-0 \
    libdrm2 \
    libgtk-3-0 \
    libnspr4 \
    libnss3 \
    libx11-xcb1 \
    libxcomposite1 \
    libxdamage1 \
    libxrandr2 \
    xdg-utils \
    libxss1 \
    && rm -rf /var/lib/apt/lists/*

# نسخ ملفات المتطلبات
COPY requirements.txt .

# تثبيت Python packages
RUN pip install --no-cache-dir -r requirements.txt

# تثبيت Playwright browsers
RUN playwright install chromium

# نسخ ملفات المشروع
COPY . .

# تشغيل النظام
CMD ["python", "auto_restart_parallel.py"]
