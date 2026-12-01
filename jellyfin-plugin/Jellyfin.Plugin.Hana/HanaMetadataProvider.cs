using System.Globalization;
using System.Text.RegularExpressions;
using Jellyfin.Data.Enums;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.Movies;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Model.Providers;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Hana;

/// <summary>Looks up movie metadata in the scraper's REST API.</summary>
public class HanaMetadataProvider(IHttpClientFactory clients, ILogger<HanaMetadataProvider> logger)
    : IRemoteMetadataProvider<Movie, MovieInfo>, IHasOrder
{
    private const string ProviderKey = "Hana";
    private const string LegacyProviderKey = "JavScraper";

    private static bool TryGetProviderId(System.Collections.Generic.IDictionary<string, string> providerIds, out string? id) =>
        (providerIds.TryGetValue(ProviderKey, out id) && !string.IsNullOrWhiteSpace(id))
        || (providerIds.TryGetValue(LegacyProviderKey, out id) && !string.IsNullOrWhiteSpace(id));

    private static readonly Regex IdRegex = new(
        @"(?<![A-Z0-9])(?<studio>FC2[-._ ]?PPV|[A-Z]{2,10})[-._ ]?(?<number>[0-9]{2,8}?)(?:LTX|4K|UNC|U)*(?![A-Z0-9])",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    /// <inheritdoc />
    public string Name => "Hana";

    /// <inheritdoc />
    public int Order => 10;

    /// <summary>Gets the stored or filename-derived release ID.</summary>
    public static string? ExtractId(BaseItem item) =>
        TryGetProviderId(item.ProviderIds, out var id)
            ? id
            : ExtractId(item.Name) ?? ExtractId(item.Path);

    /// <inheritdoc />
    public async Task<MetadataResult<Movie>> GetMetadata(MovieInfo info, CancellationToken cancellationToken)
    {
        var config = Plugin.Instance?.Configuration;
        var id = GetLookupId(info);
        if (config is null || string.IsNullOrWhiteSpace(config.ScraperBaseUrl) || id is null)
        {
            return new MetadataResult<Movie>();
        }

        using var http = clients.CreateClient();
        using var request = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        request.CancelAfter(TimeSpan.FromSeconds(Math.Max(5, config.TimeoutSeconds)));
        ScraperClient.Release? release;
        try
        {
            release = await ScraperClient.GetReleaseAsync(http, config.ScraperBaseUrl, id, request.Token).ConfigureAwait(false);
            if (release is null && config.ScrapeOnDemand
                && await ScraperClient.ScrapeAsync(http, config.ScraperBaseUrl, id, request.Token).ConfigureAwait(false))
            {
                release = await ScraperClient.GetReleaseAsync(http, config.ScraperBaseUrl, id, request.Token).ConfigureAwait(false);
            }
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            logger.LogWarning("Hana metadata request timed out for {Id}", id);
            return new MetadataResult<Movie>();
        }

        if (release is null)
        {
            return new MetadataResult<Movie>();
        }

        var movie = new Movie
        {
            Name = FirstNonBlank(release.TitleEn, release.TitleOrig) ?? info.Name ?? id,
            OriginalTitle = release.TitleOrig,
            Overview = FirstNonBlank(release.OverviewEn, release.OverviewOrig)
        };
        movie.ProviderIds[ProviderKey] = string.IsNullOrWhiteSpace(release.Id) ? id : release.Id;

        var studio = FirstNonBlank(release.StudioLabel, release.StudioOrig);
        if (studio is not null)
        {
            movie.Studios = [studio];
        }

        var date = ReleaseDate(release.ReleaseDate);
        movie.PremiereDate = date;
        movie.ProductionYear = date?.Year;
        if (release.Genres is { Count: > 0 })
        {
            movie.Genres = release.Genres.Select(genre => FirstNonBlank(genre.En, genre.Original))
                .OfType<string>().Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
        }

        var result = new MetadataResult<Movie> { Item = movie, HasMetadata = true };
        if (release.People is { Count: > 0 })
        {
            foreach (var person in release.People.Where(person => !string.IsNullOrWhiteSpace(person.Name)))
            {
                result.AddPerson(new PersonInfo
                {
                    Name = person.Name,
                    Type = string.Equals(person.Role, "director", StringComparison.OrdinalIgnoreCase)
                        ? PersonKind.Director
                        : PersonKind.Actor
                });
            }
        }

        return result;
    }

    /// <inheritdoc />
    public async Task<IEnumerable<RemoteSearchResult>> GetSearchResults(MovieInfo info, CancellationToken cancellationToken)
    {
        var config = Plugin.Instance?.Configuration;
        var id = GetLookupId(info);
        var query = id ?? info.Name;
        if (config is null || string.IsNullOrWhiteSpace(config.ScraperBaseUrl) || string.IsNullOrWhiteSpace(query))
        {
            return [];
        }

        using var http = clients.CreateClient();
        using var request = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        request.CancelAfter(TimeSpan.FromSeconds(Math.Max(5, config.TimeoutSeconds)));
        try
        {
            if (id is not null)
            {
                var release = await ScraperClient.GetReleaseAsync(http, config.ScraperBaseUrl, id, request.Token).ConfigureAwait(false);
                if (release is not null)
                {
                    var result = SearchResult(string.IsNullOrWhiteSpace(release.Id) ? id : release.Id, release.TitleEn, release.TitleOrig, release.ReleaseDate);
                    result.ImageUrl = release.Images?.Select(image => HanaImageProvider.GetImageUrl(config.ScraperBaseUrl, image))
                        .OfType<string>().FirstOrDefault();
                    return [result];
                }
            }

            var matches = await ScraperClient.SearchAsync(http, config.ScraperBaseUrl, query, request.Token).ConfigureAwait(false);
            return matches.Where(hit => !string.IsNullOrWhiteSpace(hit.Id))
                .Select(hit => SearchResult(hit.Id, hit.TitleEn, hit.TitleOrig, hit.ReleaseDate)).ToArray();
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            logger.LogWarning("Hana search request timed out");
            return [];
        }
    }

    /// <inheritdoc />
    public Task<HttpResponseMessage> GetImageResponse(string url, CancellationToken cancellationToken) =>
        HanaImageProvider.FetchImageAsync(clients, url, cancellationToken);

    private RemoteSearchResult SearchResult(string id, string? englishTitle, string? originalTitle, string? releaseDate)
    {
        var date = ReleaseDate(releaseDate);
        var result = new RemoteSearchResult
        {
            Name = FirstNonBlank(englishTitle, originalTitle) ?? id,
            SearchProviderName = Name,
            PremiereDate = date,
            ProductionYear = date?.Year
        };
        result.ProviderIds[ProviderKey] = id;
        return result;
    }

    private static string? GetLookupId(MovieInfo info) =>
        TryGetProviderId(info.ProviderIds, out var id)
            ? id
            : ExtractId(info.Name) ?? ExtractId(info.OriginalTitle) ?? ExtractId(info.Path);

    private static string? ExtractId(string? value)
    {
        if (string.IsNullOrWhiteSpace(value))
        {
            return null;
        }

        var match = IdRegex.Match(value);
        if (!match.Success)
        {
            return null;
        }

        var studio = match.Groups["studio"].Value.ToUpperInvariant();
        return $"{(studio.StartsWith("FC2", StringComparison.Ordinal) ? "FC2-PPV" : studio)}-{match.Groups["number"].Value}";
    }

    private static DateTime? ReleaseDate(string? value) =>
        DateTime.TryParse(value, CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal, out var date)
            ? date
            : null;

    private static string? FirstNonBlank(string? preferred, string? fallback) =>
        !string.IsNullOrWhiteSpace(preferred) ? preferred : !string.IsNullOrWhiteSpace(fallback) ? fallback : null;
}
