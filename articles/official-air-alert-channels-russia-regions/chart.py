"""chart.py compare.json out_en.png out_ru.png — stacked horizontal bars: per region, hours the map disagreed with the
official channel, 24.11-01.12, split into three kinds. Palette: dataviz reference slots 1-3 (validated, light)."""
import json, sys
import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
d = json.load(open(sys.argv[1]))
NAMES = {'en': {'RU-VLA': 'Vladimir', 'RU-NIZ': 'Nizhny Novgorod', 'RU-ULY': 'Ulyanovsk', 'RU-SAM': 'Samara', 'RU-TAM': 'Tambov',
                'RU-PSK': 'Pskov', 'RU-KL': 'Kalmykia', 'RU-BA': 'Bashkortostan', 'RU-CU': 'Chuvashia', 'RU-NGR': 'Novgorod',
                'RU-AST': 'Astrakhan', 'RU-LEN': 'Leningrad region'},
         'ru': {'RU-VLA': 'Владимирская', 'RU-NIZ': 'Нижегородская', 'RU-ULY': 'Ульяновская', 'RU-SAM': 'Самарская', 'RU-TAM': 'Тамбовская',
                'RU-PSK': 'Псковская', 'RU-KL': 'Калмыкия', 'RU-BA': 'Башкортостан', 'RU-CU': 'Чувашия', 'RU-NGR': 'Новгородская',
                'RU-AST': 'Астраханская', 'RU-LEN': 'Ленинградская'}}
CATS = [(('overstay',), '#257de0', {'en': 'Map still on after the official all-clear', 'ru': 'Карта горит после официального отбоя'}),
        (('map_only', 'early_start'), '#f47230', {'en': 'Map on before the official start or with no official regime', 'ru': 'Карта горит до объявления или без официального режима'}),
        (('missed', 'early_clear', 'late_start'), '#00b894', {'en': 'Official regime the map did not show', 'ru': 'Официальный режим, которого не было на карте'})]
TXT = {'en': ('Hours the relay-fed map disagreed with the official MChS channel, 24 Nov – 1 Dec 2026', 'hours', 'Source: errata alert map 5-minute snapshots; MChS channels on MAX. UAV regimes (and missile where the channel posts them).'),
       'ru': ('Часы расхождения карты (по ретрансляторам) с официальным каналом МЧС, 24 ноября – 1 декабря 2026', 'часы', 'Источник: 5-минутные снимки карты errata; каналы МЧС в MAX. Режимы БПЛА (и ракетные, где канал их публикует).')}
order = sorted(d, key=lambda k: sum(d[k]['minutes'].values()))
for lang, out in (('en', sys.argv[2]), ('ru', sys.argv[3])):
    fig, ax = plt.subplots(figsize=(11.7, 6.3), dpi=100)
    left = [0.0] * len(order)
    for keys, col, lab in CATS:
        vals = [sum(d[k]['minutes'][x] for x in keys) / 60 for k in order]
        ax.barh(range(len(order)), vals, left=left, color=col, height=0.62, edgecolor='white', linewidth=2, label=lab[lang])
        left = [a + b for a, b in zip(left, vals)]
    for i, tot in enumerate(left):
        ax.text(tot + 0.15, i, f'{tot:.1f}'.replace('.', ',' if lang == 'ru' else '.'), va='center', fontsize=10, color='#333')
    ax.set_yticks(range(len(order))); ax.set_yticklabels([NAMES[lang][k] for k in order], fontsize=11)
    ax.set_xlabel(TXT[lang][1], color='#555'); ax.set_title(TXT[lang][0], fontsize=13, loc='left', pad=12)
    for s in ('top', 'right', 'left'): ax.spines[s].set_visible(False)
    ax.spines['bottom'].set_color('#bbb'); ax.tick_params(colors='#555', length=0); ax.grid(axis='x', color='#eee'); ax.set_axisbelow(True)
    ax.legend(loc='lower right', frameon=False, fontsize=10)
    fig.text(0.01, 0.01, TXT[lang][2], fontsize=8.5, color='#777')
    fig.tight_layout(rect=(0, 0.03, 1, 1)); fig.savefig(out); plt.close(fig)
