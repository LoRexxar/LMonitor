(() => {
    const cursor = document.getElementById('boss-cursor');
    if (!cursor) return;
    const canvas = document.getElementById('boss-chart');
    const curves = JSON.parse(document.getElementById('boss-curves').textContent);
    const output = document.querySelector('output[for="boss-cursor"]');
    const cells = [...document.querySelectorAll('[data-cursor-hp]')];
    const visibility = new Map([...document.querySelectorAll('[data-curve-visible]')]
        .map(input => [Number(input.dataset.curveVisible), input]));
    const duration = Number(cursor.max);
    const left = 42, right = 18, top = 14, bottom = 25;

    function display() {
        const second = Number(cursor.value);
        output.textContent = second + ' 秒';
        const width = canvas.clientWidth, height = canvas.clientHeight;
        const scale = window.devicePixelRatio || 1;
        canvas.width = Math.round(width * scale);
        canvas.height = Math.round(height * scale);
        const g = canvas.getContext('2d');
        g.scale(scale, scale);
        const x = t => left + t / duration * (width - left - right);
        const y = pct => top + (100 - pct) / 100 * (height - top - bottom);
        const theme = getComputedStyle(canvas);
        g.font = '12px sans-serif';
        g.fillStyle = theme.getPropertyValue('--secondary');
        g.strokeStyle = theme.getPropertyValue('--grid');
        for (const pct of [0, 25, 50, 75, 100]) {
            g.fillText(pct + '%', 1, y(pct) + 4);
            g.beginPath();
            g.moveTo(left, y(pct));
            g.lineTo(width - right, y(pct));
            g.stroke();
        }
        g.fillText('0s', left, height - 4);
        g.textAlign = 'right';
        g.fillText(duration + 's', width - right, height - 4);

        const readings = new Map();
        for (const curve of curves) {
            const shown = visibility.get(curve.number).checked;
            g.strokeStyle = curve.color;
            g.fillStyle = curve.color;
            g.lineWidth = 2;
            g.beginPath();
            let last, nearest;
            for (const [t, pct] of curve.points) {
                if (shown) {
                    if (last === undefined || t - last > 5) g.moveTo(x(t), y(pct));
                    else g.lineTo(x(t), y(pct));
                    g.fillRect(x(t) - 1, y(pct) - 1, 2, 2);
                }
                if (t <= second) nearest = [t, pct];
                last = t;
            }
            g.stroke();
            if (!nearest) continue;
            if (readings.get(curve.number)?.phase !== curve.phase) {
                readings.set(curve.number, {phase: curve.phase, values: []});
            }
            if (second - nearest[0] <= 5) {
                readings.get(curve.number).values.push(curve.name + ' ' + nearest[1] + '%');
            }
        }
        for (const cell of cells) {
            const reading = readings.get(Number(cell.dataset.cursorHp));
            const inAttempt = Math.round(second * 1000) <= Number(cell.dataset.durationMs);
            cell.textContent = reading && inAttempt
                ? reading.phase + ' · ' + (reading.values.join('、') || '—')
                : '—';
        }

        g.strokeStyle = theme.getPropertyValue('--secondary');
        g.lineWidth = 1;
        g.setLineDash([4, 4]);
        g.beginPath();
        g.moveTo(x(second), top);
        g.lineTo(x(second), height - bottom);
        g.stroke();
    }

    function seek(event) {
        const bounds = canvas.getBoundingClientRect();
        cursor.value = ((event.clientX - bounds.left - left) / (bounds.width - left - right) * duration).toFixed(1);
        display();
    }

    cursor.addEventListener('input', display);
    visibility.forEach(input => input.addEventListener('change', display));
    canvas.addEventListener('pointerdown', event => {
        canvas.setPointerCapture(event.pointerId);
        seek(event);
    });
    canvas.addEventListener('pointermove', event => {
        if (canvas.hasPointerCapture(event.pointerId)) seek(event);
    });
    new ResizeObserver(display).observe(canvas);
    new MutationObserver(display).observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme', 'data-portal-theme']});
    matchMedia('(prefers-color-scheme: dark)').addEventListener('change', display);
    display();
})();
