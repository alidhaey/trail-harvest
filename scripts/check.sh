#!/usr/bin/env bash
# Comprueba el código antes de fusionar o publicar (F-057): linter, tipos y
# pruebas, a la vez. No usa tus datos ni tus credenciales.
#
#   scripts/check.sh           con el entorno .venv (o el de $VENV)
#   scripts/check.sh --clean   crea un entorno temporal con las versiones de
#                              constraints.txt, instala en él y lo usa. Así se
#                              comprueba también la instalación. Usa la red (PyPI).
#
# Código 0 si todo está bien; 1 si algo falla; 2 si no se puede empezar.
set -euo pipefail
export LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
groups=${CHECK_JOBS:-4}   # en cuántos procesos se reparten las pruebas

die() { echo "check: $1" >&2; exit 2; }

case "${1:-}" in
    "") clean= ;;
    --clean) clean=1 ;;
    -h | --help) sed -n '2,11s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) die "opción desconocida: $1 (ver --help)" ;;
esac

if [ -n "$clean" ]; then
    command -v pip >/dev/null || die "hace falta pip (en Debian: apt install python3-pip)"
    echo "Instalando en un entorno nuevo..."
    # Desde una copia: construir el paquete deja ficheros en la carpeta.
    mkdir "$tmp/src"
    tar -c --exclude=./.git --exclude=./.venv --exclude=./build --exclude='./*.egg-info' . | tar -x -C "$tmp/src"
    python3 -m venv --without-pip "$tmp/venv"
    py=$tmp/venv/bin/python
    pip -q --disable-pip-version-check --python "$py" install -c constraints.txt "$tmp/src[dev]" || die "la instalación ha fallado"
    pip --python "$py" check >/dev/null || die "hay dependencias incompatibles (pip check)"
    # Todo lo instalado tiene que tener la versión fijada.
    free=$(pip --python "$py" freeze | grep -v '^trail-harvest' | grep -vixFf <(grep -v '^#' constraints.txt) || true)
    [ -z "$free" ] || die "sin fijar en constraints.txt: $(echo $free)"
    for command in "$tmp"/venv/bin/trail-harvest*; do
        "$command" --help >/dev/null || die "no arranca: $(basename "$command")"
    done
    echo "  ✓ instalación"
else
    py=${VENV:-.venv}/bin/python
    [ -x "$py" ] || die "no hay entorno en ${VENV:-.venv} (ver «Instalación» en el README, o usa --clean)"
    py=$(cd "$(dirname "$py")" && pwd)/python
fi
for module in ruff mypy pytest; do
    "$py" -c "import $module" 2>/dev/null ||
        die "falta $module: pip --python $py install -c constraints.txt -e '.[dev]'  (o usa --clean)"
done

export PYTHONPATH=$root   # se prueba este código, no el que esté instalado
names=()
run() {   # nombre, comando...
    local name=$1; shift
    names+=("$name")
    { "$@" >"$tmp/$name.out" 2>&1 && echo 0 >"$tmp/$name.code" || echo 1 >"$tmp/$name.code"; } &
}
echo "Comprobando..."
run linter "$py" -m ruff check --no-cache .
run tipos "$py" -m mypy --cache-dir="$tmp/mypy"
for ((i = 1; i <= groups; i++)); do
    mapfile -t files < <(ls tests/test_*.py | split -n "r/$i/$groups")
    [ ${#files[@]} -eq 0 ] || run "pruebas-$i" "$py" -m pytest -o addopts= -q -p no:cacheprovider --tb=short "${files[@]}"
done
wait

failed=0 passed=0
for name in "${names[@]}"; do
    if [ "$(cat "$tmp/$name.code")" = 0 ]; then
        n=$(grep -oE '^[0-9]+ passed' "$tmp/$name.out" | cut -d' ' -f1 || true)
        passed=$((passed + ${n:-0}))
        echo "  ✓ $name"
    else
        failed=1
        echo "  ✗ $name"
        sed 's/^/      /' "$tmp/$name.out"
    fi
done
[ "$failed" = 0 ] || { echo "Hay fallos."; exit 1; }
echo "Todo correcto: $passed pruebas."
