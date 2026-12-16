# Setup PostgreSQL 16 trên vps70 và kết nối local qua SSH tunnel

Tài liệu này hướng dẫn dựng trước database PostgreSQL 16 bằng Docker trên `vps70`, khóa cổng chỉ nghe trên loopback nội bộ, và nối từ máy Windows local (`f:\repo\OptiSign`) qua SSH tunnel để chạy migration, seed, và phát triển Phase 1.

```text
Windows local (127.0.0.1:15432)
   |-- ssh -N -L 15432:127.0.0.1:5432 vps70 -->
vps70 loopback (127.0.0.1:5432)
   |-- Docker port map 127.0.0.1:5432:5432 -->
Container postgres:16-alpine (volume pg_data, không mở port 0.0.0.0)
```

> **Cảnh báo bảo mật.**
> Tuyệt đối không cấu hình `ports: ["5432:5432"]` trên `vps70` vì Docker sẽ mở cổng `0.0.0.0:5432` ra Internet và có thể vượt qua quy tắc tường lửa UFW. Luôn giữ tiền tố `127.0.0.1:5432:5432` để PostgreSQL chỉ nhận kết nối từ loopback nội bộ và SSH tunnel.

---

## Bước 1. Dựng PostgreSQL 16 trên `vps70`

SSH vào `vps70` và tạo thư mục triển khai (dùng tên ẩn danh, không chứa từ `optisigns`).

```bash
ssh vps70
mkdir -p /opt/orbit-echo/logs
cd /opt/orbit-echo
```

Tạo mật khẩu ngẫu nhiên dạng hex (chỉ gồm `0-9` và `a-f`, không cần URL-encode khi đưa vào `DATABASE_URL`) và lưu vào `.env`.

```bash
PG_PASS=$(openssl rand -hex 24)
cat <<EOF > .env
POSTGRES_USER=optibot
POSTGRES_PASSWORD=${PG_PASS}
POSTGRES_DB=optibot
EOF
chmod 600 .env
```

In ra mật khẩu một lần duy nhất để chép vào `.env` ở máy local (không dán lên Git hay chat công khai).

```bash
grep POSTGRES_PASSWORD .env
```

Tạo tệp `docker-compose.yml` ban đầu cho dịch vụ `db` (sau này khi deploy `api`, `job`, và `cloudflared`, chỉ cần thêm các service mới vào cùng tệp và giữ nguyên volume `pg_data`).

```bash
cat <<'EOF' > docker-compose.yml
services:
  db:
    image: postgres:16-alpine
    container_name: orbit-echo-db
    restart: unless-stopped
    environment:
      POSTGRES_USER: ${POSTGRES_USER:-optibot}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is required}
      POSTGRES_DB: ${POSTGRES_DB:-optibot}
    ports:
      - "127.0.0.1:5432:5432"
    volumes:
      - pg_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${POSTGRES_USER:-optibot} -d ${POSTGRES_DB:-optibot}"]
      interval: 10s
      timeout: 5s
      retries: 5

volumes:
  pg_data:
EOF
```

Khởi động container `db` và xác nhận 3 điều kiện (container `healthy`, cổng chỉ bind `127.0.0.1:5432`, và đăng nhập được bằng `psql`).

```bash
docker compose up -d db
docker compose ps
ss -tlnp | grep 5432
docker compose exec db psql -U optibot -d optibot -c "SELECT version();"
```

Kết quả đúng của lệnh `ss -tlnp | grep 5432` phải hiển thị `127.0.0.1:5432`, không xuất hiện `0.0.0.0:5432` hay `*:5432`.

---

## Bước 2. Mở SSH tunnel từ máy Windows local

Khuyến nghị ánh xạ về cổng local `15432` để tránh xung đột nếu máy Windows đã cài sẵn PostgreSQL trên cổng `5432` (nếu cổng `5432` local còn trống, có thể thay `15432` thành `5432`).

### Cách 1. Chạy lệnh trực tiếp trong PowerShell (`pwsh`)

Mở một cửa sổ terminal riêng và giữ cửa sổ này chạy trong lúc phát triển local.

```powershell
ssh -N -L 127.0.0.1:15432:127.0.0.1:5432 `
  -o ServerAliveInterval=30 `
  -o ServerAliveCountMax=3 `
  -o ExitOnForwardFailure=yes `
  vps70
```

Nếu máy chưa khai báo alias `vps70` trong `C:\Users\<user>\.ssh\config`, thay `vps70` bằng `<ssh-user>@<vps70-ip>`.

### Cách 2. Khai báo alias ngắn trong `~/.ssh/config` (khuyến nghị)

Thêm đoạn cấu hình sau vào `C:\Users\<user>\.ssh\config`.

```sshconfig
Host vps70-db
  HostName <VPS70_IP_OR_HOST>
  User <SSH_USER>
  LocalForward 127.0.0.1:15432 127.0.0.1:5432
  ServerAliveInterval 30
  ServerAliveCountMax 3
  ExitOnForwardFailure yes
```

Khi cần bật tunnel, chỉ chạy lệnh sau.

```powershell
ssh -N vps70-db
```

---

## Bước 3. Cấu hình `.env` local và kiểm tra kết nối

Tạo `.env` ở thư mục gốc project local (`f:\repo\OptiSign\.env`, đảm bảo `.env` nằm trong `.gitignore`) với chuỗi kết nối đi qua SSH tunnel.

```env
DATABASE_URL=postgresql+psycopg://optibot:<POSTGRES_PASSWORD>@127.0.0.1:15432/optibot
APP_ENV=development
```

Mở một cửa sổ PowerShell thứ hai để kiểm tra tunnel và xác thực PostgreSQL.

1. Kiểm tra cổng tunnel đang lắng nghe trên máy local.

```powershell
Test-NetConnection -ComputerName 127.0.0.1 -Port 15432
```

Kỳ vọng thấy `TcpTestSucceeded : True`.

2. Kiểm tra đăng nhập PostgreSQL qua `psycopg` (sau khi cài dependency Python của Phase 1).

```powershell
python -c "import os, psycopg; from dotenv import load_dotenv; load_dotenv(); conn = psycopg.connect(os.environ['DATABASE_URL'].replace('+psycopg', '')); print(conn.execute('SELECT current_database(), current_user, now()').fetchone()); conn.close()"
```

3. Khi codebase Phase 1 đã được scaffold, chạy migration và seed chuẩn lên DB trên `vps70` ngay từ máy local.

```powershell
alembic -c backend/alembic.ini upgrade head
python -m app.db.seed --mode base
```

> **Cảnh báo dữ liệu.**
> Không chạy `python -m app.db.seed --mode demo` khi `DATABASE_URL` đang trỏ vào database production trên `vps70`, vì các bản ghi mẫu sẽ xuất hiện trên endpoint `/api/sync/runs/latest/log`. Khi cần test giao diện offline bằng `--mode demo`, hãy tạm bỏ `DATABASE_URL` (dùng SQLite local) hoặc tạo riêng database `optibot_dev`.

---

## Bước 4. Bảo trì và chuyển sang full stack trên `vps70`

- **Sao lưu nhanh trên `vps70` trước khi sửa schema lớn.**
  ```bash
  cd /opt/orbit-echo
  docker compose exec -T db pg_dump -U optibot optibot > "backup_$(date +%F_%H%M).sql"
  ```
- **Khi deploy `api`, `job`, và `cloudflared` lên `vps70`.**
  - Giữ nguyên volume `pg_data` để không mất dữ liệu bảng `articles` và lịch sử `sync_runs`.
  - Trong `.env` trên `vps70`, đặt `DATABASE_URL=postgresql+psycopg://optibot:<POSTGRES_PASSWORD>@db:5432/optibot` và `APP_ENV=production`.
  - Có thể giữ `127.0.0.1:5432:5432` nếu vẫn muốn kiểm tra DB qua SSH tunnel, hoặc xóa mục `ports` sau khi hoàn tất triển khai.

---

## Xử lý sự cố thường gặp

| Lỗi | Nguyên nhân | Cách khắc phục |
| :--- | :--- | :--- |
| `bind [127.0.0.1]:15432: Address already in use` | Cổng `15432` trên máy Windows đang bị tiến trình khác chiếm (hoặc tunnel cũ còn mở). | Kiểm tra bằng `Get-NetTCPConnection -LocalPort 15432`, tắt tunnel cũ hoặc đổi sang `15433`. |
| `channel 2: open failed: connect failed: Connection refused` | Container `db` trên `vps70` chưa chạy, chưa `healthy`, hoặc thiếu `127.0.0.1:5432:5432`. | Chạy `docker compose ps` và `ss -tlnp \| grep 5432` trên `vps70`. |
| `FATAL: password authentication failed for user "optibot"` | Sai mật khẩu trong `.env` local, hoặc đã sửa `POSTGRES_PASSWORD` sau khi volume `pg_data` được khởi tạo. | Đối chiếu `.env` trên `vps70`. Nếu đổi mật khẩu trên volume cũ, chạy `docker compose exec db psql -U optibot -d optibot -c "ALTER USER optibot WITH PASSWORD '<new-pass>';"`. |
| Tunnel im lặng rồi mất kết nối sau vài phút | Firewall/NAT ngắt kết nối SSH nhàn rỗi. | Giữ đúng 2 tùy chọn `-o ServerAliveInterval=30 -o ServerAliveCountMax=3`. |
| `alembic` hoặc `psycopg` báo `Connection refused` dù tunnel đang mở | Đóng nhầm cửa sổ SSH tunnel hoặc sai số cổng giữa lệnh `-L` và `DATABASE_URL`. | Chạy lại `Test-NetConnection 127.0.0.1 -Port 15432` và kiểm tra khớp cổng trong `.env`. |
