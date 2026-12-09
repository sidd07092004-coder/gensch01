FROM python:3.12-slim

WORKDIR /app

# Install system dependencies required for compiling Python extensions
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Create a dedicated production virtual environment
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Upgrade pip and install application dependencies directly into the active venv
RUN pip install --no-cache-dir --upgrade pip
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy over application source code
COPY . .

EXPOSE 8005

# Run the backend using the virtual environment's explicit uvicorn path
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8005"]