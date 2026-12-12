# Verified Visual Selection & Attribution

- Candidate image URLs must come from structured search results or official IR assets.
- Every URL must pass `proxy_validate_image` (HTTPS:443, single DNS IP pin, no redirects, PNG/JPEG/WebP magic-byte check, EXIF stripped).
- Always render using the returned opaque `/api/v1/assets/img/{opaque_id}` URL with source domain attribution.
