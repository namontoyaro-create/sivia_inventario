(() => {
  const archivo = document.querySelector('#evidencia');
  const fotoDispositivo = document.querySelector('#foto-dispositivo');
  const archivoSeleccionado = document.querySelector('#archivo-seleccionado');
  const indicadorCamara = document.querySelector('#indicador-camara');
  const panelArchivo = document.querySelector('#panel-archivo');
  const panelCamara = document.querySelector('#panel-camara');
  const video = document.querySelector('#video-camara');
  const lienzo = document.querySelector('#lienzo-camara');
  const iniciar = document.querySelector('#iniciar-camara');
  const abrirCamara = document.querySelector('#abrir-camara');
  const limpiar = document.querySelector('#limpiar-evidencia');
  const capturar = document.querySelector('#capturar-camara');
  const formulario = document.querySelector('#form-evidencia');
  const estadoAnalisis = document.querySelector('#estado-analisis');
  const botonAnalizar = formulario?.querySelector('.boton-analizar');
  const estadoCamara = document.querySelector('#estado-camara');
  const vistaEvidencia = document.querySelector('#vista-evidencia');
  const sinVista = document.querySelector('#sin-vista-evidencia');
  let urlVista = null;
  let flujo;
  let generacionCamara = 0;

  const esperarVideo = () => new Promise((resolve, reject) => {
    if (video.readyState >= 2 && video.videoWidth && video.videoHeight) {
      resolve();
      return;
    }
    let temporizador;
    const limpiarEventos = () => {
      clearTimeout(temporizador);
      video.removeEventListener('loadeddata', disponible);
      video.removeEventListener('error', errorVideo);
    };
    const disponible = () => { limpiarEventos(); resolve(); };
    const errorVideo = () => { limpiarEventos(); reject(new Error('Video no disponible')); };
    video.addEventListener('loadeddata', disponible, { once: true });
    video.addEventListener('error', errorVideo, { once: true });
    temporizador = setTimeout(errorVideo, 10000);
  });

  const estado = (mensaje, activo = false) => {
    if (estadoCamara) estadoCamara.textContent = mensaje;
    if (indicadorCamara) {
      indicadorCamara.textContent = activo ? 'Cámara lista' : 'Cámara inactiva';
      indicadorCamara.dataset.activa = activo ? 'si' : 'no';
    }
    if (capturar) capturar.disabled = !activo;
  };

  const detenerCamara = () => {
    generacionCamara += 1;
    if (flujo) flujo.getTracks().forEach((pista) => pista.stop());
    flujo = undefined;
    if (video) video.srcObject = null;
    estado('Activa la cámara para capturar la evidencia.');
  };
  const iniciarAnalisis = () => {
    if (estadoAnalisis) estadoAnalisis.hidden = false;
    if (botonAnalizar) botonAnalizar.disabled = true;
    if (capturar) capturar.disabled = true;
  };
  const activarModo = (modo) => {
    const camara = modo === 'camara';
    if (!camara) detenerCamara();
    panelCamara.hidden = !camara;
    panelArchivo.hidden = camara;
    document.querySelectorAll('[data-modo]').forEach((boton) => {
      boton.classList.toggle('activo', boton.dataset.modo === modo);
    });
  };

  document.querySelectorAll('[data-modo]').forEach((boton) => boton.addEventListener('click', () => {
    activarModo(boton.dataset.modo);
  }));
  abrirCamara?.addEventListener('click', () => {
    activarModo('camara');
    iniciar?.click();
  });
  limpiar?.addEventListener('click', () => {
    detenerCamara();
    formulario?.reset();
    if (urlVista) URL.revokeObjectURL(urlVista);
    urlVista = null;
    if (vistaEvidencia) { vistaEvidencia.removeAttribute('src'); vistaEvidencia.hidden = true; }
    if (sinVista) sinVista.hidden = false;
    archivo.name = 'evidencia';
    fotoDispositivo.removeAttribute('name');
    if (archivoSeleccionado) archivoSeleccionado.textContent = 'Ninguna imagen seleccionada.';
    activarModo('archivo');
    if (botonAnalizar) {
      botonAnalizar.disabled = false;
      botonAnalizar.textContent = '\ud83d\udd0e Analizar imagen';
    }
    if (capturar) capturar.disabled = true;
    if (estadoAnalisis) estadoAnalisis.hidden = true;
    if (estadoCamara) estadoCamara.textContent = 'Activa la c\u00e1mara para capturar la evidencia.';
  });
  iniciar?.addEventListener('click', async () => {
    detenerCamara();
    const intento = generacionCamara;
    if (!window.isSecureContext) {
      estado('La cámara en vivo requiere HTTPS en el celular. Usa Elegir imagen o Tomar foto.');
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      estado('Este navegador no permite la cámara en vivo. Usa Elegir imagen o Tomar foto.');
      return;
    }
    iniciar.disabled = true;
    estado('Solicitando acceso a la cámara…');
    try {
      const nuevoFlujo = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false });
      if (intento !== generacionCamara) {
        nuevoFlujo.getTracks().forEach((pista) => pista.stop());
        return;
      }
      flujo = nuevoFlujo;
      video.srcObject = flujo;
      await video.play();
      await esperarVideo();
      if (intento !== generacionCamara) return;
      if (!video.videoWidth || !video.videoHeight || video.readyState < 2) throw new Error('Video no disponible');
      estado('Cámara activa. Encuadra los productos y captura.', true);
      flujo.getVideoTracks().forEach((pista) => pista.addEventListener('ended', () => {
        if (intento === generacionCamara) detenerCamara();
      }, { once: true }));
    } catch (error) {
      if (intento !== generacionCamara) return;
      detenerCamara();
      estado(error?.name === 'NotAllowedError'
        ? 'Permite el acceso a la cámara en el navegador y en Android, o usa Subir fotografía.'
        : 'No se pudo iniciar el video. Comprueba la cámara o usa Subir fotografía.');
    } finally {
      iniciar.disabled = false;
    }
  });
  capturar?.addEventListener('click', () => {
    if (!video.videoWidth || !video.videoHeight) {
      if (estadoCamara) estadoCamara.textContent = 'La c\u00e1mara a\u00fan no est\u00e1 lista. Espera un momento e int\u00e9ntalo otra vez.';
      return;
    }
    lienzo.width = video.videoWidth;
    lienzo.height = video.videoHeight;
    lienzo.getContext('2d').drawImage(video, 0, 0);
    lienzo.toBlob((blob) => {
      if (!blob) {
        if (estadoCamara) estadoCamara.textContent = 'No se pudo crear la captura. Int\u00e9ntalo nuevamente.';
        return;
      }
      const datos = new DataTransfer();
      datos.items.add(new File([blob], 'captura-sivia.jpg', { type: 'image/jpeg' }));
      archivo.files = datos.files;
      archivo.name = 'evidencia';
      fotoDispositivo.removeAttribute('name');
      detenerCamara();
      iniciarAnalisis();
      formulario.requestSubmit();
    }, 'image/jpeg', 0.92);
  });
  const seleccionarArchivo = (seleccionado, otro) => {
    if (!seleccionado.files.length) return;
    otro.value = '';
    otro.removeAttribute('name');
    seleccionado.name = 'evidencia';
    activarModo('archivo');
    if (urlVista) URL.revokeObjectURL(urlVista);
    urlVista = URL.createObjectURL(seleccionado.files[0]);
    if (vistaEvidencia) { vistaEvidencia.src = urlVista; vistaEvidencia.hidden = false; }
    if (sinVista) sinVista.hidden = true;
    if (archivoSeleccionado) archivoSeleccionado.textContent = `Imagen seleccionada: ${seleccionado.files[0].name}`;
    if (botonAnalizar) { botonAnalizar.disabled = false; botonAnalizar.textContent = 'Analizar imagen seleccionada'; }
  };
  archivo?.addEventListener('change', () => seleccionarArchivo(archivo, fotoDispositivo));
  fotoDispositivo?.addEventListener('change', () => seleccionarArchivo(fotoDispositivo, archivo));
  formulario?.addEventListener('submit', (evento) => {
    if (!archivo.files.length && !fotoDispositivo.files.length) {
      evento.preventDefault();
      if (archivoSeleccionado) archivoSeleccionado.textContent = 'Selecciona una imagen o toma una foto antes de analizar.';
      activarModo('archivo');
      return;
    }
    iniciarAnalisis();
  });
  window.addEventListener('pagehide', () => { detenerCamara(); if (urlVista) URL.revokeObjectURL(urlVista); });
})();
