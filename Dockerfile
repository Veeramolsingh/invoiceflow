FROM python:3.11-slim

# Run as a non-root user (uid 1000): required by Hugging Face Spaces, good practice everywhere.
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user PATH=/home/user/.local/bin:$PATH PYTHONUNBUFFERED=1
WORKDIR /home/user/app

COPY --chown=user requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt

COPY --chown=user app ./app
COPY --chown=user static ./static
COPY --chown=user data ./data
COPY --chown=user scripts ./scripts

# Hosts inject PORT (Render, Railway); Hugging Face Spaces uses 7860.
ENV PORT=7860
EXPOSE 7860
# GROQ_API_KEY comes from the host's secret settings at runtime, never baked into the image.
CMD uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips="*"
