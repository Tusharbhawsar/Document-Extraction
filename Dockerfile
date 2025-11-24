# Use official Python base image
FROM python:3.10

# Set working directory
WORKDIR /app

# Copy and install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the rest of the app
COPY . .

# Expose FastAPI port
EXPOSE 8004

# Run the app
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8004"]
