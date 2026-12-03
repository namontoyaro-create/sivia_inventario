(() => {
  const input = document.querySelector('#audio');
  const iniciar = document.querySelector('#grabar-audio');
  const textoGrabar = document.querySelector('#texto-grabar');
  const estado = document.querySelector('#estado-audio');
  const insignia = document.querySelector('#insignia-estado-voz');
  const vista = document.querySelector('#vista-audio');
  const resultado = document.querySelector('#resultado-transcripcion');
  const texto = document.querySelector('#texto-transcripcion');
  if (!input || !iniciar || !estado) return;

  let grabador = null;
  let flujo = null;
  let partes = [];
  let procesando = false;
  let urlTemporal = null;
  const formulario = document.querySelector('#form-instruccion-voz');
  const hablar = (contenido) => {
    if (!contenido || !('speechSynthesis' in window)) return;
    window.speechSynthesis.cancel();
    const mensaje = new SpeechSynthesisUtterance(contenido);
    const voces = window.speechSynthesis.getVoices();
    mensaje.voice = voces.find((voz) => voz.lang.toLowerCase() === 'es-pe') || voces.find((voz) => voz.lang.toLowerCase().startsWith('es')) || null;
    mensaje.lang = mensaje.voice?.lang || 'es-PE';
    window.speechSynthesis.speak(mensaje);
  };
  const interpretar = async () => {
    actualizarEstado('procesando', 'Consultando SIVIA...');
    try {
      const respuesta = await fetch(formulario.action, {method: 'POST', body: new FormData(formulario)});
      if (!respuesta.ok) throw new Error('No se pudo consultar. Intenta nuevamente.');
      const pagina = new DOMParser().parseFromString(await respuesta.text(), 'text/html');
      const panel = pagina.querySelector('.operacion-panel');
      if (!panel) throw new Error('La respuesta no está disponible.');
      document.querySelector('.operacion-panel').replaceWith(panel);
      actualizarEstado('resultado', 'Resultado disponible.');
      hablar(panel.querySelector('[data-hablar]')?.dataset.hablar);
    } catch (error) { mostrarError(error.message); }
  };
  formulario?.addEventListener('submit', (evento) => { evento.preventDefault(); void interpretar(); });
  document.querySelectorAll('[data-pregunta]').forEach((boton) => boton.addEventListener('click', () => {
    texto.value = boton.dataset.pregunta;
    resultado.hidden = false;
    void interpretar();
  }));
  document.addEventListener('click', (evento) => {
    const boton = evento.target.closest('[data-hablar]');
    if (boton) hablar(boton.dataset.hablar);
  });

  const actualizarEstado = (tipo, mensaje) => {
    estado.textContent = mensaje;
    estado.dataset.estado = tipo;
    if (!insignia) return;
    const etiquetas = { listo: 'Listo', grabando: 'Grabando', procesando: 'Procesando', resultado: 'Resultado', error: 'Error' };
    insignia.textContent = etiquetas[tipo] || 'Listo';
    insignia.className = `estado-voz estado-${tipo}`;
  };
  const detenerFlujo = () => {
    if (flujo) flujo.getTracks().forEach((pista) => pista.stop());
    flujo = null;
  };
  const cambiarControles = (ocupado) => {
    iniciar.disabled = ocupado;
    input.disabled = ocupado;
    iniciar.setAttribute('aria-pressed', String(!!grabador && grabador.state === 'recording'));
    if (textoGrabar) textoGrabar.textContent = grabador?.state === 'recording' ? 'Detener' : 'Hablar';
  };
  const mostrarError = (mensaje) => {
    procesando = false;
    actualizarEstado('error', `Error: ${mensaje}`);
    cambiarControles(false);
  };
  const prepararVista = (archivo) => {
    if (!archivo || archivo.size === 0) {
      mostrarError('no se detect\u00f3 audio. Intenta nuevamente.');
      return false;
    }
    if (archivo.size > 25 * 1024 * 1024) {
      mostrarError('el audio supera el l\u00edmite de 25 MB.');
      return false;
    }
    if (urlTemporal) URL.revokeObjectURL(urlTemporal);
    urlTemporal = URL.createObjectURL(archivo);
    vista.src = urlTemporal;
    vista.hidden = false;
    return true;
  };
  const transcribir = async (archivo) => {
    if (procesando || !prepararVista(archivo)) return;
    procesando = true;
    cambiarControles(true);
    actualizarEstado('procesando', 'Procesando audio y transcribiendo localmente...');
    try {
      const datos = new FormData();
      datos.append('audio', archivo, archivo.name);
      const respuesta = await fetch('/asistente-voz/transcribir', { method: 'POST', body: datos });
      const cuerpo = await respuesta.json().catch(() => ({ ok: false, error: 'El servidor devolvi\u00f3 una respuesta no v\u00e1lida.' }));
      if (!respuesta.ok || !cuerpo.ok) throw new Error(cuerpo.error || 'No se pudo transcribir el audio.');
      texto.value = cuerpo.transcripcion;
      resultado.hidden = false;
      actualizarEstado('resultado', 'Transcripci\u00f3n completada. Revisa el texto antes de interpretarlo.');
      // Solo las preguntas se consultan automáticamente; las operaciones siguen requiriendo revisión.
      if (/^¿?\s*(qué|que|cuál|cual|cuáles|cuales|cuánto|cuanto|cuántos|cuantos|dime)(\s|$)/i.test(texto.value.trim()) && !/\b(entrada|salida|registrar|agregar|retirar|ajustar)\b/i.test(texto.value)) void interpretar();
    } catch (error) {
      mostrarError(error.message || 'No se pudo transcribir el audio.');
      return;
    }
    procesando = false;
    cambiarControles(false);
  };
  const iniciarTranscripcion = (archivo) => {
    void transcribir(archivo).catch((error) => mostrarError(error?.message || 'No se pudo transcribir el audio.'));
  };

  input.addEventListener('change', () => {
    const archivo = input.files?.[0];
    if (archivo) { iniciarTranscripcion(archivo); input.value = ''; }
  });
  iniciar.addEventListener('click', async () => {
    if (grabador?.state === 'recording') {
      iniciar.disabled = true;
      actualizarEstado('procesando', 'Preparando audio para transcribir...');
      grabador.stop();
      return;
    }
    iniciar.disabled = true;
    if (!window.isSecureContext) {
      mostrarError('el micrófono necesita HTTPS en el celular. En la laptop abre http://127.0.0.1:8000; también puedes subir un audio.');
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      mostrarError('este navegador no permite acceder al micrófono. Abre SIVIA en Chrome o sube un audio.');
      return;
    }
    if (typeof MediaRecorder === 'undefined') {
      mostrarError('este navegador no admite grabación de audio. Actualízalo o sube un audio.');
      return;
    }
    try {
      detenerFlujo();
      flujo = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mime = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'].find((tipo) => MediaRecorder.isTypeSupported(tipo)) || '';
      grabador = mime ? new MediaRecorder(flujo, { mimeType: mime }) : new MediaRecorder(flujo);
      partes = [];
      grabador.ondataavailable = (evento) => { if (evento.data?.size > 0) partes.push(evento.data); };
      grabador.onerror = () => {
        detenerFlujo();
        grabador = null;
        mostrarError('la grabaci\u00f3n fall\u00f3. Intenta nuevamente.');
      };
      grabador.onstop = () => {
        detenerFlujo();
        const tipo = grabador?.mimeType || 'audio/webm';
        const blob = new Blob(partes, { type: tipo });
        grabador = null;
        if (blob.size === 0) {
          mostrarError('no se gener\u00f3 audio v\u00e1lido. Revisa el permiso del micr\u00f3fono.');
          return;
        }
        const extension = tipo.startsWith('audio/mp4') ? 'm4a' : (tipo.startsWith('audio/ogg') ? 'ogg' : 'webm');
        iniciarTranscripcion(new File([blob], `grabacion-${Date.now()}.${extension}`, { type: tipo }));
      };
      grabador.start();
      actualizarEstado('grabando', 'Grabando... Pulsa Detener cuando termines.');
      cambiarControles(false);
    } catch (error) {
      detenerFlujo();
      grabador = null;
      const mensajes = {
        NotAllowedError: 'el permiso del micrófono está bloqueado. Permítelo en el navegador y en la configuración del dispositivo.',
        SecurityError: 'el navegador bloqueó el micrófono. Revisa los permisos del sitio.',
        NotFoundError: 'no se encontró un micrófono. Conecta uno y vuelve a intentarlo.',
        NotReadableError: 'el micrófono está ocupado o no está disponible. Cierra otras aplicaciones que lo usen.',
        AbortError: 'se interrumpió el acceso al micrófono. Inténtalo otra vez.'
      };
      mostrarError(mensajes[error?.name] || 'no se pudo iniciar la grabación. Comprueba el micrófono o sube un audio.');
    }
  });
})();
