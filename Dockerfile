 
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app

RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources
# Install system packages required for psycopg2 (Postgres) and building dependencies
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libpq-dev && rm -rf /var/lib/apt/lists/*
# Builder
FROM base AS builder
COPY requirements.txt .
# Build wheels for all dependencies to avoid copying compilers to the final image
RUN pip wheel --no-cache-dir --no-deps --wheel-dir /app/wheels -r requirements.txt

# Runtime (Final Production Image)
FROM base AS runtime
# Create a non-root user for security
RUN addgroup --system shepherd && adduser --system --ingroup shepherd shepherd

# Copy the pre-built wheels and install them
COPY --from=builder /app/wheels /wheels
RUN pip install --no-cache /wheels/*

# Copy the Django project code and assign ownership to the non-root user
COPY --chown=shepherd:shepherd . .
USER shepherd

# Expose the Daphne port and set the ASGI entrypoint
EXPOSE 8000
CMD ["daphne", "-b", "0.0.0.0", "-p", "8000", "shepherd"]


