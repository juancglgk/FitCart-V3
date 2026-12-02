"""Auditoría local de ofertas.json. No modifica datos ni llama a ninguna IA."""
import json, re, sys
from pathlib import Path

FILE = Path(sys.argv[1] if len(sys.argv) > 1 else "ofertas.json")

def grams(name):
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|g|gr|ml|cl|l|litros?)\b", str(name).lower())
    if not m: return None
    n = float(m.group(1).replace(',', '.')); u = m.group(2)
    return n * (1000 if u in ('kg','l','litro','litros') else 10 if u == 'cl' else 1)

def main():
    data = json.loads(FILE.read_text(encoding='utf-8'))
    errors, warnings, sin_fecha = [], [], []
    ids = [x.get('id') for x in data]
    if len(ids) != len(set(ids)): errors.append('Hay IDs duplicados.')
    for i, o in enumerate(data, 1):
        name = o.get('producto', f'fila {i}')
        p = o.get('precio'); ps = o.get('precioSocio'); ppk = o.get('precioPorKg'); dto = o.get('descuentoPct')
        if not isinstance(ps, (int,float)) or ps <= 0: errors.append(f'{name}: precioSocio ausente/no positivo.')
        if isinstance(p,(int,float)) and isinstance(ps,(int,float)) and ps > p + 0.02:
            warnings.append(f'{name}: precioSocio ({ps}) superior al precio ({p}).')
        if isinstance(dto,(int,float)) and not 0 <= dto <= 90: warnings.append(f'{name}: descuentoPct sospechoso ({dto}).')
        g = grams(name)
        if g and g > 0 and isinstance(ppk,(int,float)) and ppk > 0:
            # El €/kg del folleto puede referirse al precio rebajado o al anterior (tachado): se aceptan ambos.
            candidatos = [x for x in (ps, p, o.get('precioAnterior')) if isinstance(x,(int,float)) and x > 0]
            if candidatos:
                mejor = min(abs(c * 1000 / g - ppk) / max(c * 1000 / g, 0.01) for c in candidatos)
                if mejor > 0.25:
                    esperado = ps * 1000 / g
                    warnings.append(f'{name}: €/kg indicado {ppk:.2f}, calculado {esperado:.2f} (diferencia {mejor:.0%}).')
                if isinstance(ps,(int,float)) and abs(ps - ppk) / ppk < 0.03 and not 900 <= g <= 1100:
                    errors.append(f'{name}: el precio ({ps}) coincide con el €/kg ({ppk}) pero el envase pesa {g:.0f} g: probable confusión.')
        if not o.get('fechaFin'):
            sin_fecha.append(name)
        if o.get('origenDato') == 'historico_reutilizado':
            warnings.append(f'{name}: oferta recuperada del histórico, no verificada en esta ejecución.')
    if sin_fecha:
        warnings.append(f'{len(sin_fecha)} ofertas sin fechaFin estructurada (se usa el texto de validez). Ej.: {sin_fecha[0]}')
    print(f'Ofertas analizadas: {len(data)}\nErrores: {len(errors)}\nAvisos: {len(warnings)}')
    for x in errors: print('ERROR:', x)
    for x in warnings: print('AVISO:', x)
    return 1 if errors else 0
if __name__ == '__main__': raise SystemExit(main())
