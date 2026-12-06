.PHONY: demo test snapshot restore

demo:
	sh scripts/demo.sh

test:
	cd backend && python -m pytest -q

snapshot:
	docker compose exec -T postgres pg_dump -U echo --clean --if-exists --no-owner echo_final > demo/snapshot.sql

restore:
	docker compose exec -T postgres psql -U echo -d postgres -c "drop database if exists echo_final" -c "create database echo_final"
	docker compose exec -T postgres psql -U echo -d echo_final < demo/snapshot.sql
