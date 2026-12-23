// d06 lab notebook: print the rail's time stamps from their datetime attributes (UTC, as
// written by transform.py from the runs datasets).
document.querySelectorAll('time[data-nb]').forEach(function (t) {
  var s = t.getAttribute('datetime') || '';
  var f = t.getAttribute('data-nb');
  var d = s.slice(0, 10), hm = s.slice(11, 16);
  t.textContent = f === 'date' ? d : f === 'time' ? hm : (d + ' ' + hm);
});
