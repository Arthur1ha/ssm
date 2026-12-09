/* Open the space settings directly from the home header. */
function SpaceMenu({ onOpen, open = false }) {
  return <button type="button" className="icon-button space-menu__trigger" aria-label="空间设置" title="空间设置"
    aria-haspopup="dialog" aria-expanded={open} aria-controls="space-settings-dialog" onClick={onOpen}>
    <Icon name="settings" size={18}/>
  </button>;
}
window.SpaceMenu = SpaceMenu;
