# Managing VyOS with VyManager (`VYMANAGER.md`)

Upstream source and docs for [VyManager](https://github.com/Community-VyProjects/VyManager) live in the Community-VyProjects repo. This guide walks through enabling the VyOS `1.5.x` HTTPS APIs and running VyManager either on a separate Linux host (recommended) or inside Podman on the LS1046A router.

---

## 1. CLI-First Router, Optional Web GUI

VyOS keeps its entire state in `/config/config.boot` and applies edits atomically from the CLI. Most routers never need a web server at all.

When you run several sites or want a browser UI for firewall tables, interfaces, and live shell tabs, VyOS `1.5.x` ships both **REST** and **GraphQL** HTTPS APIs. [VyManager](https://github.com/Community-VyProjects/VyManager) layers a modern web app on top of those APIs plus managed SSH keys.

---

## 2. Architecture & Where to Host It

VyManager runs as three containers:

```mermaid
flowchart LR
    UI["Frontend (Node.js / Next.js :3000)"] --> API["Backend (Python FastAPI :8000)"]
    UI --> DB["Database (PostgreSQL :5432)"]
    API --> DB
    API -->|"HTTPS REST + GraphQL + SSH"| Router["VyOS Frontier (LS1046A)"]
```

| Hosting Option | Where Containers Run | Practical Trade-Off |
| :--- | :--- | :--- |
| **External Host (`§4.1`, Recommended)** | Any Linux `x86_64` or `aarch64` box with `podman-compose` | Keeps Node.js, FastAPI, and database writes off your router eMMC and keeps ports `:3000`/`:8000` off the perimeter box. |
| **On-Router Podman (`§4.2`, Lab Only)** | Inside VyOS Podman on the LS1046A (`8 GB` DDR4) | Needs no second machine, though database writes hit eMMC and you **must** block `:3000`, `:8000`, and `:5432` on WAN ports. |

> [!CAUTION]
> **Protect ports `3000`, `8000`, and `5432` before connecting WAN.** VyManager holds full admin API and SSH keys to your router. Its `TRUSTED_ORIGINS` setting only checks browser login headers; it is not a packet filter. Isolate the UI on a trusted management VLAN or VRF and read upstream [VyManager security notes](https://github.com/Community-VyProjects/VyManager#security-considerations).

---

## 3. Step 1: Turn On VyOS REST & GraphQL APIs

Both hosting modes need an API key on VyOS. Log in to your router over SSH or the USB-C serial console and generate a 64-character hex key:

```bash
openssl rand -hex 64
```

Save that key in your password manager. Next, open config mode and enable REST and GraphQL (paste your key in place of `<SECURE_API_KEY>`, with no `<` or `>` characters):

```text
configure
set service https api keys id vymanager key '<SECURE_API_KEY>'
set service https api rest
set service https api graphql
set service https api graphql authentication type key
commit
save
exit
```

---

## 4. Step 2: Deploy the Containers

### 4.1 Option A: External Linux Host with Podman (Recommended)

1. Install [`podman`](https://podman.io/docs/installation) and [`podman-compose`](https://podman-desktop.io/docs/compose/setting-up-compose) on your management host (`<SERVER_IP>`).
2. Create a folder and generate three fresh secrets:
   ```bash
   mkdir -p ~/vymanager && cd ~/vymanager
   echo "POSTGRES_PASSWORD=$(openssl rand -hex 32)"
   echo "SSH_KEY=$(openssl rand -hex 64)"
   echo "SHARED_SECRET=$(openssl rand -base64 32)"
   ```
3. Write `docker-compose.yml` (replace `<POSTGRES_PASSWORD>` with your generated string; note port `5432` stays private on `vymanager-network`):
   ```yaml
   services:
     postgres:
       image: postgres:16-alpine
       container_name: vymanager-postgres
       environment:
         POSTGRES_USER: vymanager
         POSTGRES_PASSWORD: <POSTGRES_PASSWORD>
         POSTGRES_DB: vymanager
       volumes:
         - postgres_data:/var/lib/postgresql/data
       restart: unless-stopped
       networks:
         - vymanager-network
       healthcheck:
         test: ["CMD-SHELL", "pg_isready -U vymanager -d vymanager"]
         interval: 10s
         timeout: 5s
         retries: 5
         start_period: 10s

     backend:
       image: ghcr.io/community-vyprojects/vymanager-backend:beta
       container_name: vymanager-backend
       ports:
         - "8000:8000"
       volumes:
         - ./certs:/usr/local/share/ca-certificates/custom:ro
       env_file:
         - .env
       restart: unless-stopped
       networks:
         - vymanager-network
       depends_on:
         postgres:
           condition: service_healthy
       healthcheck:
         test: ["CMD", "curl", "-f", "http://localhost:8000/docs"]
         interval: 30s
         timeout: 10s
         retries: 3
         start_period: 40s

     frontend:
       image: ghcr.io/community-vyprojects/vymanager-frontend:beta
       container_name: vymanager-frontend
       ports:
         - "3000:3000"
       env_file:
         - .env
       depends_on:
         backend:
           condition: service_healthy
         postgres:
           condition: service_healthy
       restart: unless-stopped
       networks:
         - vymanager-network

   networks:
     vymanager-network:
       driver: bridge

   volumes:
     postgres_data:
       driver: local
   ```
4. Write `.env` in the same folder using the **same** `<POSTGRES_PASSWORD>`, plus `<SSH_KEY>`, `<SHARED_SECRET>`, and `<SERVER_IP>`:
   ```ini
   SSH_ENCRYPTION_KEY=<SSH_KEY>
   DATABASE_URL=postgresql://vymanager:<POSTGRES_PASSWORD>@postgres:5432/vymanager
   FRONTEND_URL=http://frontend:3000

   BETTER_AUTH_SECRET=<SHARED_SECRET>
   BETTER_AUTH_URL=http://<SERVER_IP>:3000
   NEXT_PUBLIC_APP_URL=http://<SERVER_IP>:3000
   TRUSTED_ORIGINS=http://<SERVER_IP>:3000,http://localhost:3000

   NODE_ENV=production
   VYMANAGER_ENV=production
   BACKEND_URL=http://backend:8000
   ```
5. Start the three containers and open `http://<SERVER_IP>:3000`:
   ```bash
   podman-compose up -d
   ```

---

### 4.2 Option B: On-Router `aarch64` Podman Hosting

> [!WARNING]
> `allow-host-networks` opens ports `3000`, `8000`, and `5432` on the router itself. Commit `firewall ipv4 input filter` and `ipv6 input filter` drop rules for those ports on every WAN interface **before** plugging in your ISP cable.

1. In VyOS operational mode, create the persistent database folder under `/config`, pull the tested `arm64` images (`postgres:15-alpine` matches the `arm64` API build schema), and generate three secrets:
   ```bash
   mkdir -p /config/vymanager/db
   add container image postgres:15-alpine
   add container image ghcr.io/mihakralj/vymanager-api:beta-arm64
   add container image ghcr.io/mihakralj/vymanager-ui:beta-arm64

   openssl rand -hex 32      # -> <POSTGRES_PASSWORD>
   openssl rand -hex 64      # -> <SSH_KEY>
   openssl rand -base64 32   # -> <SHARED_SECRET>
   ```
2. Fill in `<SECURE_API_KEY>`, `<POSTGRES_PASSWORD>`, `<SSH_KEY>`, `<SHARED_SECRET>`, and your LAN IP `<ROUTER_LAN_IP>` (if `eth0` has no IP yet, add `set interfaces ethernet eth0 address 10.1.99.99/24`), then commit:
   ```text
   configure
   set service https api rest
   set service https api graphql
   set service https api graphql authentication type key
   set service https api keys id vymanager key '<SECURE_API_KEY>'

   set container name vymanager-db image 'postgres:15-alpine'
   set container name vymanager-db allow-host-networks
   set container name vymanager-db environment POSTGRES_USER value 'vymanager'
   set container name vymanager-db environment POSTGRES_PASSWORD value '<POSTGRES_PASSWORD>'
   set container name vymanager-db environment POSTGRES_DB value 'vymanager'
   set container name vymanager-db volume db-data source '/config/vymanager/db'
   set container name vymanager-db volume db-data destination '/var/lib/postgresql/data'

   set container name vymanager-api image 'ghcr.io/mihakralj/vymanager-api:beta-arm64'
   set container name vymanager-api allow-host-networks
   set container name vymanager-api volume ssh-keys source '/home/vyos/.ssh'
   set container name vymanager-api volume ssh-keys destination '/root/.ssh'
   set container name vymanager-api environment DATABASE_URL value 'postgresql://vymanager:<POSTGRES_PASSWORD>@127.0.0.1:5432/vymanager'
   set container name vymanager-api environment BETTER_AUTH_SECRET value '<SHARED_SECRET>'
   set container name vymanager-api environment BETTER_AUTH_URL value 'http://<ROUTER_LAN_IP>:8000'
   set container name vymanager-api environment FRONTEND_URL value 'http://<ROUTER_LAN_IP>:3000'
   set container name vymanager-api environment SSH_ENCRYPTION_KEY value '<SSH_KEY>'

   set container name vymanager-ui image 'ghcr.io/mihakralj/vymanager-ui:beta-arm64'
   set container name vymanager-ui allow-host-networks
   set container name vymanager-ui environment BACKEND_URL value 'http://127.0.0.1:8000'
   set container name vymanager-ui environment BETTER_AUTH_SECRET value '<SHARED_SECRET>'
   set container name vymanager-ui environment BETTER_AUTH_URL value 'http://<ROUTER_LAN_IP>:3000'
   set container name vymanager-ui environment NEXT_PUBLIC_APP_URL value 'http://<ROUTER_LAN_IP>:3000'
   set container name vymanager-ui environment DATABASE_URL value 'postgresql://vymanager:<POSTGRES_PASSWORD>@127.0.0.1:5432/vymanager'
   set container name vymanager-ui environment FRONTEND_URL value 'http://<ROUTER_LAN_IP>:3000'
   set container name vymanager-ui environment TRUSTED_ORIGINS value 'http://<ROUTER_LAN_IP>:3000,http://127.0.0.1:3000'
   set container name vymanager-ui environment NODE_ENV value 'production'
   set container name vymanager-ui environment VYMANAGER_ENV value 'production'
   set container name vymanager-ui environment SSH_ENCRYPTION_KEY value '<SSH_KEY>'

   commit
   save
   exit
   ```
3. Browse to `http://<ROUTER_LAN_IP>:3000` from your LAN workstation.

---

### 4.3 Step 3: Pair the Router in the Browser UI

1. Register your local VyManager admin login on first page load and save it in your password manager.
2. Add a **Site** (such as `Lab`), then add an **Instance** pointing to your router IP (`127.0.0.1` for on-router §4.2, or `<ROUTER_LAN_IP>` for external §4.1), your `<SECURE_API_KEY>`, and SSH username `vyos`.
3. Click the three-dot menu on the new instance, generate a **VyManager SSH key**, and add its public key on VyOS:
   ```text
   configure
   set system login user vyos authentication public-keys vymanager type 'ssh-ed25519'
   set system login user vyos authentication public-keys vymanager key '<VYMANAGER_PUBLIC_KEY_BODY>'
   commit
   save
   exit
   ```
4. Click **Save** in VyManager and confirm the status badge reads **`SSH Key Configured`**. Browser console tabs, container views, and visual config editors are ready.
