/* ==========================================================================
   ORBIT AI v0.5.3 — Interactive Landing Page Behavior
   Zero external dependencies. Progressive enhancement & full keyboard a11y.
   ========================================================================== */

(() => {
  'use strict';

  const SCREENSHOTS = [
    {
      src: 'images/dashboard.png',
      tag: 'Dashboard',
      title: 'Main Dashboard',
      caption: 'Voice orb, quick desktop actions, live system health gauges, and conversation preview (official v0.5.0 UI screenshot).'
    },
    {
      src: 'images/onboarding-welcome.png',
      tag: 'Onboarding',
      title: 'First-Launch Welcome',
      caption: 'Guided 30-second first-launch wizard introducing voice interaction, smart chat, and desktop automation.'
    },
    {
      src: 'images/onboarding-gemini.png',
      tag: 'Onboarding',
      title: 'AI Setup & Offline Mode',
      caption: 'Connect your own Google Gemini API key or start immediately in Offline Mode with local wake word and commands.'
    },
    {
      src: 'images/onboarding-startup.png',
      tag: 'Onboarding',
      title: 'Startup & Privacy',
      caption: 'Optional Windows startup preferences and clear local-first privacy controls.'
    },
    {
      src: 'images/settings-general.png',
      tag: 'Settings',
      title: 'General Preferences',
      caption: 'Configure everyday behavior, wake word listening, and interface options.'
    },
    {
      src: 'images/settings-gemini.png',
      tag: 'Settings',
      title: 'AI Providers',
      caption: 'Choose Google Gemini, OpenAI-compatible APIs, local Ollama models, or Offline Mode.'
    },
    {
      src: 'images/settings-startup.png',
      tag: 'Settings',
      title: 'Startup & System Tray',
      caption: 'Control system tray behavior, launch-on-boot toggle, and background wake listening.'
    },
    {
      src: 'images/settings-updates.png',
      tag: 'Settings',
      title: 'Software Updates',
      caption: 'Manual and background update checks with SHA-256 verification and automatic rollback safety.'
    }
  ];

  const PS_COMMANDS = {
    installer: {
      cmd: 'Get-FileHash .\\ORBIT-AI-Setup-0.5.3-win64.exe -Algorithm SHA256',
      expected: '216E1CEBFEC8C2EA9FC7426D8D9C2BAD652AF30000A124BD60514924312D26C4'
    },
    portable: {
      cmd: 'Get-FileHash .\\ORBIT-AI-0.5.3-win64-portable.zip -Algorithm SHA256',
      expected: 'F0106DB116614E0ED1ABF77760FD8C4F3089B2103A649DEC360607C4A964ACAC'
    }
  };

  /* ------------------------------------------------------------------------
     Sticky Header Scroll State & Mobile Menu Drawer
     ------------------------------------------------------------------------ */
  const siteHeader = document.getElementById('siteHeader');
  const menuToggle = document.getElementById('menuToggle');
  const mobileDrawer = document.getElementById('mobileDrawer');

  const updateHeaderState = () => {
    if (!siteHeader) return;
    siteHeader.classList.toggle('is-scrolled', window.scrollY > 12);
  };
  updateHeaderState();
  window.addEventListener('scroll', updateHeaderState, { passive: true });

  const setDrawerOpen = (open) => {
    if (!menuToggle || !mobileDrawer) return;
    menuToggle.setAttribute('aria-expanded', String(open));
    mobileDrawer.hidden = !open;
  };

  if (menuToggle && mobileDrawer) {
    menuToggle.addEventListener('click', () => {
      const isOpen = menuToggle.getAttribute('aria-expanded') === 'true';
      setDrawerOpen(!isOpen);
    });

    mobileDrawer.addEventListener('click', (event) => {
      if (event.target.closest('a')) {
        setDrawerOpen(false);
      }
    });

    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && menuToggle.getAttribute('aria-expanded') === 'true') {
        setDrawerOpen(false);
        menuToggle.focus();
      }
    });

    window.addEventListener('resize', () => {
      if (window.innerWidth > 860) {
        setDrawerOpen(false);
      }
    });
  }

  /* ------------------------------------------------------------------------
     Toast Notification Helper
     ------------------------------------------------------------------------ */
  const toastEl = document.getElementById('toast');
  let toastTimer = null;

  const showToast = (message) => {
    if (!toastEl) return;
    toastEl.textContent = message;
    toastEl.classList.add('is-visible');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      toastEl.classList.remove('is-visible');
    }, 2400);
  };

  /* ------------------------------------------------------------------------
     Clipboard Copy Buttons (SHA-256 & PowerShell Command)
     ------------------------------------------------------------------------ */
  const copyText = async (value) => {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value);
      return;
    }
    const helper = document.createElement('textarea');
    helper.value = value;
    helper.setAttribute('readonly', '');
    helper.style.position = 'fixed';
    helper.style.opacity = '0';
    document.body.appendChild(helper);
    helper.select();
    document.execCommand('copy');
    helper.remove();
  };

  document.querySelectorAll('.copy-btn').forEach((btn) => {
    const labelSpan = btn.querySelector('span');
    const originalText = labelSpan ? labelSpan.textContent : 'Copy';
    let resetTimer = null;

    btn.addEventListener('click', async () => {
      const value = btn.getAttribute('data-copy') || '';
      const label = btn.getAttribute('data-label') || 'Value';
      if (!value) return;

      try {
        await copyText(value);
        btn.classList.add('is-copied');
        if (labelSpan) labelSpan.textContent = 'Copied!';
        showToast(`${label} copied to clipboard`);
        if (resetTimer) clearTimeout(resetTimer);
        resetTimer = window.setTimeout(() => {
          btn.classList.remove('is-copied');
          if (labelSpan) labelSpan.textContent = originalText;
        }, 1900);
      } catch {
        showToast('Could not copy automatically — select and press Ctrl+C.');
      }
    });
  });

  /* ------------------------------------------------------------------------
     PowerShell Verification Command Tabs
     ------------------------------------------------------------------------ */
  const psCommandEl = document.getElementById('psCommand');
  const psExpectedEl = document.getElementById('psExpected');
  const copyPsBtn = document.getElementById('copyPsBtn');

  document.querySelectorAll('.code-tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      const key = tab.getAttribute('data-cmd');
      const entry = key ? PS_COMMANDS[key] : null;
      if (!entry) return;

      document.querySelectorAll('.code-tab').forEach((t) => {
        const active = t === tab;
        t.classList.toggle('is-active', active);
        t.setAttribute('aria-selected', String(active));
      });

      if (psCommandEl) psCommandEl.textContent = entry.cmd;
      if (psExpectedEl) psExpectedEl.textContent = entry.expected;
      if (copyPsBtn) copyPsBtn.setAttribute('data-copy', entry.cmd);
    });
  });

  /* ------------------------------------------------------------------------
     Screenshots Filter Tabs & Horizontal Rail Arrows
     ------------------------------------------------------------------------ */
  const rail = document.getElementById('screenshotRail');
  const railPrev = document.getElementById('railPrev');
  const railNext = document.getElementById('railNext');
  const shotCards = Array.from(document.querySelectorAll('.shot-card'));

  const updateRailArrows = () => {
    if (!rail || !railPrev || !railNext) return;
    const maxScroll = Math.max(0, rail.scrollWidth - rail.clientWidth);
    railPrev.disabled = rail.scrollLeft <= 4;
    railNext.disabled = rail.scrollLeft >= maxScroll - 4;
  };

  if (rail) {
    rail.addEventListener('scroll', updateRailArrows, { passive: true });
    window.addEventListener('resize', updateRailArrows);
    updateRailArrows();

    const scrollStep = () => Math.max(300, Math.floor(rail.clientWidth * 0.72));
    if (railPrev) {
      railPrev.addEventListener('click', () => {
        rail.scrollBy({ left: -scrollStep(), behavior: 'smooth' });
      });
    }
    if (railNext) {
      railNext.addEventListener('click', () => {
        rail.scrollBy({ left: scrollStep(), behavior: 'smooth' });
      });
    }
  }

  document.querySelectorAll('.filter-tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      const filter = tab.getAttribute('data-filter') || 'all';

      document.querySelectorAll('.filter-tab').forEach((t) => {
        const active = t === tab;
        t.classList.toggle('is-active', active);
        t.setAttribute('aria-selected', String(active));
      });

      shotCards.forEach((card) => {
        const category = card.getAttribute('data-category');
        card.hidden = filter !== 'all' && category !== filter;
      });

      if (rail) {
        rail.scrollTo({ left: 0, behavior: 'smooth' });
        window.requestAnimationFrame(updateRailArrows);
      }
    });
  });

  /* ------------------------------------------------------------------------
     Accessible Full-Screen Lightbox Viewer
     ------------------------------------------------------------------------ */
  const lightbox = document.getElementById('lightbox');
  const lightboxImg = document.getElementById('lightboxImg');
  const lightboxTag = document.getElementById('lightboxTag');
  const lightboxTitle = document.getElementById('lightboxTitle');
  const lightboxCounter = document.getElementById('lightboxCounter');
  const lightboxCaption = document.getElementById('lightboxCaption');
  const lightboxThumbs = document.getElementById('lightboxThumbs');
  const lightboxClose = document.getElementById('lightboxClose');
  const lightboxPrev = document.getElementById('lightboxPrev');
  const lightboxNext = document.getElementById('lightboxNext');

  let currentIndex = 0;
  let lastTrigger = null;
  let thumbButtons = [];

  if (lightboxThumbs) {
    thumbButtons = SCREENSHOTS.map((shot, idx) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'lightbox-thumb';
      btn.setAttribute('aria-label', `View ${shot.title}`);
      const img = document.createElement('img');
      img.src = shot.src;
      img.alt = '';
      img.loading = 'lazy';
      btn.appendChild(img);
      btn.addEventListener('click', () => showSlide(idx));
      lightboxThumbs.appendChild(btn);
      return btn;
    });
  }

  const showSlide = (idx) => {
    const total = SCREENSHOTS.length;
    currentIndex = (idx + total) % total;
    const shot = SCREENSHOTS[currentIndex];
    if (!shot) return;

    if (lightboxImg) {
      lightboxImg.src = shot.src;
      lightboxImg.alt = `${shot.title} — ${shot.caption}`;
    }
    if (lightboxTag) lightboxTag.textContent = shot.tag;
    if (lightboxTitle) lightboxTitle.textContent = shot.title;
    if (lightboxCounter) lightboxCounter.textContent = `${currentIndex + 1} / ${total}`;
    if (lightboxCaption) lightboxCaption.textContent = shot.caption;

    thumbButtons.forEach((btn, i) => {
      const active = i === currentIndex;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-current', active ? 'true' : 'false');
    });
  };

  const openLightbox = (idx, trigger) => {
    if (!lightbox) return;
    lastTrigger = trigger || document.activeElement;
    showSlide(idx);
    lightbox.hidden = false;
    document.body.style.overflow = 'hidden';
    if (lightboxClose) lightboxClose.focus();
  };

  const closeLightbox = () => {
    if (!lightbox || lightbox.hidden) return;
    lightbox.hidden = true;
    document.body.style.overflow = '';
    if (lastTrigger && typeof lastTrigger.focus === 'function') {
      lastTrigger.focus();
    }
  };

  document.querySelectorAll('[data-open-lightbox]').forEach((el) => {
    el.addEventListener('click', () => {
      const idx = Number(el.getAttribute('data-open-lightbox') || 0);
      openLightbox(idx, el);
    });
  });

  shotCards.forEach((card) => {
    card.addEventListener('click', () => {
      const idx = Number(card.getAttribute('data-index') || 0);
      openLightbox(idx, card);
    });
  });

  if (lightboxClose) lightboxClose.addEventListener('click', closeLightbox);
  if (lightboxPrev) lightboxPrev.addEventListener('click', () => showSlide(currentIndex - 1));
  if (lightboxNext) lightboxNext.addEventListener('click', () => showSlide(currentIndex + 1));

  if (lightbox) {
    lightbox.addEventListener('click', (event) => {
      if (event.target.hasAttribute('data-close-lightbox')) {
        closeLightbox();
      }
    });
  }

  document.addEventListener('keydown', (event) => {
    if (!lightbox || lightbox.hidden) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      closeLightbox();
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      showSlide(currentIndex - 1);
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      showSlide(currentIndex + 1);
    }
  });
})();
