# MiB ramcheck may take without forcing swap, from vm_stat's output. Only two pools that do not overlap: free pages
# and half of the file-backed ones (these already hold the speculative pages; purgeable pages overlap other pools and
# are not counted). At most 8 GiB; 0 if the output cannot be read.
/page size of [0-9]+ bytes/ { for (i = 1; i < NF; i++) if ($i == "of") size = $(i + 1) }
/^Pages free:/ { gsub("\\.", "", $NF); free = $NF; f = 1 }
/^File-backed pages:/ { gsub("\\.", "", $NF); file = $NF; b = 1 }
END {
  if (!size || !f || !b) { print 0; exit }
  m = int((free + file / 2) * size / 1048576)
  print (m > 8192 ? 8192 : m)
}
