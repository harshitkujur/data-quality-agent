# Stop auto mode without stopping the container
curl -X POST http://localhost:8000/demo/auto/stop

# Stop and remove the container (keeps the image and data volume)
podman stop dq-agent && podman rm dq-agent

# Remove the image
podman rmi dq-agent

# Remove the data volume. DESTROYS the simulated billing history; the next start regenerates 30 days
podman volume rm dq-data

# Remove local build artifacts (not your .env)
rm -rf .venv __pycache__ src/__pycache__ data/