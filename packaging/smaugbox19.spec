%global pg_prefix %{_libdir}/smaugbox/pgsql-19
# The private libdir is reached via RPATH. Do not satisfy system libpq
# dependencies with these copies or require a system copy of our own libraries.
%global __provides_exclude_from ^%{pg_prefix}/.*$
%global __requires_exclude ^lib(pq|ecpg|ecpg_compat|pgtypes)\.so

Name:           smaugbox19
Version:        %{postgres_version}
Release:        %{postgres_release}.pgdg%{postgres_el_minor}.vector%{vector_version}.pgdg%{vector_release}.%{vector_el_minor}.8%{?dist}
Summary:        PostgreSQL 19 with 32 KiB pages and pgvector
License:        PostgreSQL
URL:            https://github.com/mwheiss/smaugbox
ExclusiveArch:  x86_64
Source0:        postgresql-%{postgres_version}.tar.bz2
Source1:        v%{vector_version}.tar.gz
Source2:        validate.py
Source3:        smaugbox19.service
Source4:        postgresql-19-sysusers.conf
Source5:        regress.sh
Source6:        upgrade.py
Source7:        build-stock.sh
Patch0:         postgresql-19-rpm-pgsql.patch
Patch1:         postgresql-19-conf.patch
Patch2:         postgresql-19-var-run-socket.patch
Patch3:         postgresql-19-perl-rpath.patch
Patch4:         hnsw-32k.patch
Patch5:         postgresql-19-regress-32k.patch
Patch6:         pgvector-32k-tests.patch
Patch7:         ivfflat-32k.patch
Patch8:         ivfflat-32k-tests.patch

# Exercise the preceding published binaries in the isolated build root.
BuildRequires:  smaugbox19 >= 19.0-1.pgdg3.vector1.0.0.pgdg1.3.4
BuildRequires:  rpm
BuildRequires:  gcc, make, bison, flex, perl, patch, python3
BuildRequires:  diffutils, gzip, bzip2, tar
BuildRequires:  perl-IPC-Run, perl-Test-Harness, perl-Test-Simple, perl-Time-HiRes
BuildRequires:  pkgconfig, readline-devel, zlib-devel
BuildRequires:  libicu-devel, lz4-devel, libzstd-devel, openssl-devel
BuildRequires:  libcurl-devel, liburing-devel, systemd-devel, systemd-rpm-macros
%{?systemd_requires}

%description
PostgreSQL 19, client tools, and pgvector built together from PGDG sources.
This build uses 32 KiB database pages and supports up to 8000 vector,
16000 halfvec, and 256000 bit dimensions in HNSW and IVFFlat indexes.

%prep
%setup -q -n postgresql-%{postgres_version} -a 1
%patch -P 0 -p0
%patch -P 1 -p0
%patch -P 2 -p0
%patch -P 3 -p0
pushd pgvector-%{vector_version}
%patch -P 4 -p1 -F 0
%patch -P 6 -p1 -F 0
%patch -P 7 -p1 -F 0
%patch -P 8 -p1 -F 0
popd
%patch -P 5 -p1 -F 0

%build
export CFLAGS="%{optflags}"
./configure --prefix=%{pg_prefix} --with-blocksize=32 --enable-rpath \
    --with-icu --with-lz4 --with-zstd --with-openssl --with-libcurl \
    --with-liburing --with-systemd --with-system-tzdata=%{_datadir}/zoneinfo
%make_build world-bin

%install
make DESTDIR=%{buildroot} install-world-bin
export LD_LIBRARY_PATH="%{buildroot}%{pg_prefix}/lib"
pg_config="%{buildroot}%{pg_prefix}/bin/pg_config"
test "$("$pg_config" --pkglibdir)" = "%{buildroot}%{pg_prefix}/lib"
test "$("$pg_config" --sharedir)" = "%{buildroot}%{pg_prefix}/share"
grep -qx '#define BLCKSZ 32768' "$("$pg_config" --includedir-server)/pg_config.h"
# PGXS sees the staged libdir. Keep it out of the extension's RUNPATH
# and map staged header names back to the installed paths in debuginfo.
%make_build -C pgvector-%{vector_version} PG_CONFIG="$pg_config" \
    enable_rpath=no COPT="-ffile-prefix-map=%{buildroot}="
make -C pgvector-%{vector_version} PG_CONFIG="$pg_config" enable_rpath=no install
install -Dm0644 %{SOURCE3} %{buildroot}%{_unitdir}/smaugbox19.service
install -Dm0644 %{SOURCE4} %{buildroot}%{_sysusersdir}/smaugbox19.conf
install -d -m0700 %{buildroot}%{_sharedstatedir}/pgsql/smaugbox19
cp pgvector-%{vector_version}/LICENSE pgvector-LICENSE

%check
prefix="%{buildroot}%{pg_prefix}"
previous=$(rpm -q smaugbox19)
echo "Upgrade baseline: $previous"
legacy=
case "$previous" in
    smaugbox19-19.0-1.pgdg3.vector1.0.0.pgdg1.3.4.*) legacy=--legacy ;;
esac
python3 -B %{SOURCE6} "%{pg_prefix}/bin" "$prefix/bin" $legacy
make -C src/test/regress all
bash %{SOURCE5} "$prefix" "$PWD/pgvector-%{vector_version}"
bash %{SOURCE7} "%{SOURCE0}" "%{SOURCE1}" "$PWD/stock-check" "%{?_smp_build_ncpus}"
python3 %{SOURCE2} "$prefix/bin" --stock-bin "$PWD/stock-check/pgsql/bin"

%pre
%sysusers_create_package %{name} %{SOURCE4}

%post
%systemd_post smaugbox19.service

%preun
%systemd_preun smaugbox19.service

%postun
%systemd_postun smaugbox19.service

%files
%license COPYRIGHT pgvector-LICENSE
%dir %{_libdir}/smaugbox
%{pg_prefix}
%{_unitdir}/smaugbox19.service
%{_sysusersdir}/smaugbox19.conf
%attr(0700,postgres,postgres) %dir %{_sharedstatedir}/pgsql/smaugbox19

%changelog
* Tue Dec 29 2026 SmaugBox maintainers - 19.0-1.pgdg3.vector1.0.0.pgdg1.3.8
- Check a populated 4096D cosine HNSW graph in place across an RPM upgrade.

* Sat Dec 26 2026 SmaugBox maintainers - 19.0-1.pgdg3.vector1.0.0.pgdg1.3.7
- Gate both index methods on an inline 32 KiB to external 8 KiB logical restore.

* Sat Dec 26 2026 SmaugBox maintainers - 19.0-1.pgdg3.vector1.0.0.pgdg1.3.6
- Require exact ranked distances when probing all IVFFlat lists.

* Sat Dec 26 2026 SmaugBox maintainers - 19.0-1.pgdg3.vector1.0.0.pgdg1.3.5
- Add separate 32 KiB IVFFlat patches and check previous RPM indexes in place.

* Sat Dec 26 2026 SmaugBox maintainers - 19.0-1.pgdg3.vector1.0.0.pgdg1.3.4
- Gate builds on the pgvector SQL and TAP suites for 32 KiB PostgreSQL.

* Sat Dec 26 2026 SmaugBox maintainers - 19.0-1.pgdg3.vector1.0.0.pgdg1.3.3
- Validate the staged PostgreSQL binaries against the 32 KiB regression profile.

* Sat Dec 26 2026 SmaugBox maintainers - 19.0-1.pgdg3.vector1.0.0.pgdg1.3.2
- Build the matched server and extension with 32 KiB data pages.
