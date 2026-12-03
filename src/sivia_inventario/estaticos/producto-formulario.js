(() => {
  const campos = ['codigo', 'producto', 'categoria', 'categoria_ia', 'presentacion', 'stock_registrado'];
  const destino = { codigo: 'vista-codigo', producto: 'vista-producto', categoria: 'vista-categoria', categoria_ia: 'vista-clase', presentacion: 'vista-presentacion' };
  const stock = document.querySelector('#stock_registrado');
  const codigoBarras = document.querySelector('[name="codigo_barras"]');
  const resultadoCodigo = document.querySelector('#resultado-codigo-barras');
  const entradaExistente = document.querySelector('#entrada-producto-existente');
  let busquedaActual = 0;
  async function buscarCodigo() {
    if (!resultadoCodigo) return;
    const codigo = codigoBarras.value.trim();
    const busqueda = ++busquedaActual;
    entradaExistente.hidden = true;
    if (!/^[0-9]{8,14}$/.test(codigo)) { resultadoCodigo.textContent = ''; return; }
    resultadoCodigo.textContent = 'Buscando en el catálogo…';
    try {
      const respuesta = await fetch(`/inventario/buscar-codigo-barras?codigo=${encodeURIComponent(codigo)}`);
      if (!respuesta.ok) throw new Error('No disponible');
      const datos = await respuesta.json();
      if (busqueda !== busquedaActual) return;
      if (!datos.encontrado) { resultadoCodigo.textContent = 'Código no encontrado. Revisa el proveedor y los precios antes de guardar.'; return; }
      const p = datos.producto;
      resultadoCodigo.textContent = `Ya existe ${p.nombre} (${p.presentacion}), código ${p.id}. Revisa sus datos; puedes registrar una entrada.`;
      entradaExistente.hidden = false;
      for (const [nombre, valor] of Object.entries({producto: p.nombre, categoria: p.categoria, presentacion: p.presentacion, proveedor: p.proveedor, precio_compra: p.precio_compra, precio_venta: p.precio_venta})) {
        const campo = document.querySelector(`[name="${nombre}"]`);
        if (campo && valor != null) campo.value = valor;
      }
      actualizar();
    } catch (_) { if (busqueda === busquedaActual) resultadoCodigo.textContent = 'No se pudo consultar el código. Inténtalo nuevamente.'; }
  }
  codigoBarras?.addEventListener('change', buscarCodigo);
  codigoBarras?.addEventListener('input', () => { busquedaActual++; if (entradaExistente) entradaExistente.hidden = true; if (resultadoCodigo) resultadoCodigo.textContent = ''; });
  function actualizar() {
    campos.forEach((campo) => { const origen = document.querySelector(`#${campo}`); const vista = document.querySelector(`#${destino[campo]}`); if (origen && vista) vista.textContent = origen.value || (campo === 'categoria_ia' ? 'Sin seleccionar' : '—'); });
    const cantidad = Number(stock?.value || 0); const estado = document.querySelector('#vista-estado');
    document.querySelector('#vista-stock').textContent = `${cantidad} unidades`;
    estado.textContent = cantidad < 10 ? 'Stock bajo' : 'Stock normal';
    estado.className = `badge ${cantidad < 10 ? 'bajo' : 'normal'}`;
  }
  campos.forEach((campo) => document.querySelector(`#${campo}`)?.addEventListener('input', actualizar));
  document.querySelector('#categoria_ia')?.addEventListener('change', actualizar);
  document.querySelector('#fotografia')?.addEventListener('change', (event) => {
    const archivo = event.target.files?.[0]; if (!archivo) return;
    const url = URL.createObjectURL(archivo);
    ['previsualizacion-foto', 'previsualizacion-tarjeta'].forEach((id) => { const imagen = document.querySelector(`#${id}`); imagen.src = url; imagen.hidden = false; });
    ['placeholder-foto', 'placeholder-tarjeta'].forEach((id) => { document.querySelector(`#${id}`).hidden = true; });
  });
  actualizar();
})();
