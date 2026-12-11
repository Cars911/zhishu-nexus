let runtimePromise = null;
let activeOutput = '';

async function getRuntime() {
    if (!runtimePromise) {
        runtimePromise = (async () => {
            try {
                importScripts('https://cdn.jsdelivr.net/pyodide/v0.28.2/full/pyodide.js');
                return await loadPyodide({
                    stdout: text => { activeOutput += text; },
                    stderr: text => { activeOutput += text; },
                });
            } catch (error) {
                runtimePromise = null;
                throw error;
            }
        })();
    }
    return runtimePromise;
}

self.addEventListener('message', async event => {
    const { id, code } = event.data || {};
    activeOutput = '';
    self.postMessage({ id, type: 'loading' });

    try {
        const pyodide = await getRuntime();
        self.postMessage({ id, type: 'ready' });
        await pyodide.runPythonAsync(String(code || ''));
        self.postMessage({
            id,
            type: 'result',
            ok: true,
            output: activeOutput || '（程序已运行，没有输出）',
        });
    } catch (error) {
        self.postMessage({
            id,
            type: 'result',
            ok: false,
            output: `${activeOutput}${activeOutput ? '\n' : ''}${error.name || 'Error'}: ${error.message || error}`,
        });
    }
});